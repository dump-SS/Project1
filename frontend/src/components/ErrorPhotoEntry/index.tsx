/** 题本拍照录入：上传、抽取草稿、人工校对后显式保存。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChangeEvent } from 'react'
import { Alert, Button, Form, Input, Modal, Select, Tag } from 'antd'
import { CameraOutlined, ReloadOutlined, SaveOutlined } from '@ant-design/icons'
import {
  createErrorRecord,
  extractErrorRecordPhoto,
  ERROR_CAUSE_LABEL,
  ERROR_INTENT_LABEL,
  type ErrorCause,
  type ErrorIntent,
  type ErrorPhotoExtraction,
  type ErrorRecord,
  type ErrorRecordStage,
} from '@/services/errorBook'
import {
  deleteMedia,
  fetchMedia,
  uploadMedia,
  validateImageFile,
} from '@/services/fMedia'
import styles from './index.module.css'

type Phase = 'idle' | 'uploading' | 'extracting' | 'draft' | 'needs_retake' | 'saving'

const SUBJECT_OPTIONS = [
  { value: 'YW', label: '语文' },
  { value: 'SX', label: '数学' },
  { value: 'YY', label: '英语' },
  { value: 'WL', label: '物理' },
  { value: 'HX', label: '化学' },
  { value: 'SW', label: '生物' },
  { value: 'ZZ', label: '思想政治' },
  { value: 'LS', label: '历史' },
  { value: 'DL', label: '地理' },
  { value: 'other', label: '其他' },
]

interface ErrorPhotoEntryProps {
  open: boolean
  onClose: () => void
  initialSubject?: string
  onSaved?: (record: ErrorRecord) => void
}

export default function ErrorPhotoEntry({
  open,
  onClose,
  initialSubject = 'SX',
  onSaved,
}: ErrorPhotoEntryProps) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [mediaKey, setMediaKey] = useState<string | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const [rawText, setRawText] = useState('')
  const [warnings, setWarnings] = useState<string[]>([])
  const [subject, setSubject] = useState(initialSubject)
  const [errorCause, setErrorCause] = useState<ErrorCause | undefined>()
  const [intent, setIntent] = useState<ErrorIntent | undefined>()
  const [error, setError] = useState<string | null>(null)

  const inputRef = useRef<HTMLInputElement>(null)
  const localUrlRef = useRef<string | null>(null)
  const serverUrlRef = useRef<string | null>(null)
  const mediaKeyRef = useRef<string | null>(null)
  const savedRef = useRef(false)
  const abortRef = useRef<AbortController | null>(null)

  const reset = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    if (localUrlRef.current) URL.revokeObjectURL(localUrlRef.current)
    if (serverUrlRef.current) URL.revokeObjectURL(serverUrlRef.current)
    localUrlRef.current = null
    serverUrlRef.current = null
    mediaKeyRef.current = null
    savedRef.current = false
    setPhase('idle')
    setMediaKey(null)
    setPreview(null)
    setRawText('')
    setWarnings([])
    setError(null)
    setErrorCause(undefined)
    setIntent(undefined)
    setSubject(initialSubject)
  }, [initialSubject])

  useEffect(() => {
    if (!open) reset()
  }, [open, reset])

  useEffect(() => {
    return () => {
      abortRef.current?.abort()
      if (localUrlRef.current) URL.revokeObjectURL(localUrlRef.current)
      if (serverUrlRef.current) URL.revokeObjectURL(serverUrlRef.current)
    }
  }, [])

  const closeModal = useCallback(
    (force = false) => {
      if (phase === 'saving' && !force) return
      const key = mediaKeyRef.current
      // 仅显式取消/重拍删除；保存成功保留原图，不随会话卸载自动删除。
      if (key && !savedRef.current) {
        void deleteMedia(key).catch((err) => {
          console.warn('[error-photo] 取消时删除原图失败', err)
        })
      }
      reset()
      onClose()
    },
    [onClose, phase, reset],
  )

  const runExtraction = useCallback(async (key: string, signal: AbortSignal) => {
    setPhase('extracting')
    setError(null)
    try {
      const result: ErrorPhotoExtraction = await extractErrorRecordPhoto(key, signal)
      if (signal.aborted) return
      setWarnings(result.warnings ?? [])
      if (result.status === 'ready' && result.rawText) {
        setRawText(result.rawText)
        setPhase('draft')
      } else {
        setPhase('needs_retake')
        if (!result.warnings?.length) setWarnings(['照片模糊或包含多题，请重新拍摄后再试'])
      }
    } catch (err) {
      if (signal.aborted) return
      setError(err instanceof Error ? `抽取失败：${err.message}` : '抽取失败，请稍后重试')
      setPhase('idle') // 已上传的 key 与预览保留，可重试抽取
    }
  }, [])

  const handleFile = useCallback(
    async (event: ChangeEvent<HTMLInputElement>) => {
      const file = event.target.files?.[0]
      event.target.value = ''
      if (!file) return
      const invalid = validateImageFile(file)
      if (invalid) {
        setError(invalid)
        return
      }

      abortRef.current?.abort()
      const controller = new AbortController()
      abortRef.current = controller
      const previousKey = mediaKeyRef.current
      // 重拍是显式弃用旧图：先删旧对象并清旧草稿，再上传新图，避免失败后 key/预览错配
      if (previousKey) {
        void deleteMedia(previousKey).catch((err) => {
          console.warn('[error-photo] 重拍删除旧原图失败', err)
        })
        mediaKeyRef.current = null
        setMediaKey(null)
      }

      setError(null)
      setWarnings([])
      setRawText('')
      setPhase('uploading')
      if (localUrlRef.current) URL.revokeObjectURL(localUrlRef.current)
      localUrlRef.current = URL.createObjectURL(file)
      setPreview(localUrlRef.current)

      try {
        const uploaded = await uploadMedia(file, controller.signal)
        if (controller.signal.aborted) return
        mediaKeyRef.current = uploaded.key
        setMediaKey(uploaded.key)

        // 预览取回失败不阻断抽取/保存（本地 file 预览仍在）
        void fetchMedia(uploaded.key, controller.signal)
          .then((blob) => {
            if (controller.signal.aborted) return
            if (serverUrlRef.current) URL.revokeObjectURL(serverUrlRef.current)
            serverUrlRef.current = URL.createObjectURL(blob)
            setPreview(serverUrlRef.current)
          })
          .catch(() => {})

        await runExtraction(uploaded.key, controller.signal)
      } catch (err) {
        if (controller.signal.aborted) return
        setError(err instanceof Error ? `上传失败：${err.message}` : '上传失败，请检查网络后重试')
        setPhase('idle')
      }
    },
    [runExtraction],
  )

  const handleSave = async () => {
    const text = rawText.trim()
    const key = mediaKeyRef.current
    if (!text || !key || phase === 'saving') return
    setPhase('saving')
    setError(null)
    const stage: ErrorRecordStage = errorCause || intent ? 'organized' : 'raw'
    try {
      const record = await createErrorRecord({
        subject,
        rawText: text,
        mediaKey: key,
        errorCause,
        intent,
        stage,
      })
      savedRef.current = true
      onSaved?.(record)
      closeModal(true)
    } catch (err) {
      // 草稿、mediaKey、预览全部保留，用户可直接重试保存
      setError(err instanceof Error ? `保存失败，草稿已保留：${err.message}` : '保存失败，草稿已保留，请重试')
      setPhase('draft')
    }
  }

  const busy = phase === 'uploading' || phase === 'extracting' || phase === 'saving'

  return (
    <Modal
      open={open}
      title="拍照录入题本"
      width={720}
      footer={null}
      onCancel={() => closeModal()}
      maskClosable={!busy}
      closable={!busy}
      destroyOnHidden
    >
      <div className={styles.wrap}>
        <input
          ref={inputRef}
          type="file"
          accept="image/jpeg,image/png,image/webp,image/gif"
          capture="environment"
          hidden
          onChange={handleFile}
          data-testid="error-photo-input"
        />

        <div className={styles.toolbar}>
          <Button
            type="primary"
            icon={<CameraOutlined />}
            onClick={() => inputRef.current?.click()}
            disabled={busy}
          >
            {phase === 'uploading' ? '上传中…' : phase === 'extracting' ? '抽取中…' : '拍照 / 选图'}
          </Button>
          {mediaKey && phase !== 'uploading' && phase !== 'extracting' && (
            <Button
              icon={<ReloadOutlined />}
              onClick={() => inputRef.current?.click()}
              disabled={busy}
            >
              重拍
            </Button>
          )}
          {mediaKey && phase === 'idle' && (
            <Button
              onClick={() => {
                abortRef.current?.abort()
                const controller = new AbortController()
                abortRef.current = controller
                void runExtraction(mediaKey, controller.signal)
              }}
            >
              重试抽取
            </Button>
          )}
        </div>

        {preview && (
          <div className={styles.preview}>
            <img src={preview} alt="待录入的题目照片" />
          </div>
        )}

        {error && <Alert type="error" showIcon message={error} className={styles.alert} />}

        {phase === 'needs_retake' && (
          <Alert
            type="warning"
            showIcon
            message="这张照片暂时无法确定题面，请重拍"
            description={warnings.map((w) => <div key={w}>{w}</div>)}
            className={styles.alert}
          />
        )}

        {(phase === 'draft' || phase === 'saving') && (
          <Form layout="vertical" className={styles.form}>
            {warnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message="请人工核对以下内容"
                description={warnings.map((w) => <div key={w}>{w}</div>)}
                className={styles.alert}
              />
            )}
            <div className={styles.row}>
              <Form.Item label="学科" required>
                <Select value={subject} onChange={setSubject} options={SUBJECT_OPTIONS} />
              </Form.Item>
              <Form.Item label="整理状态">
                <Tag>
                  {errorCause || intent ? '已整理（有错因或意图）' : '待整理（仍可正常使用）'}
                </Tag>
              </Form.Item>
            </div>
            <Form.Item label="题目原文（请校对后保存）" required>
              <Input.TextArea
                value={rawText}
                onChange={(e) => setRawText(e.target.value)}
                autoSize={{ minRows: 4, maxRows: 10 }}
                maxLength={4000}
                showCount
                placeholder="抽取结果只是草稿，请核对公式、图形和题目边界"
                data-testid="error-photo-draft"
              />
            </Form.Item>
            <div className={styles.row}>
              <Form.Item label="错因（可留空）">
                <Select
                  allowClear
                  value={errorCause}
                  onChange={setErrorCause}
                  options={(Object.keys(ERROR_CAUSE_LABEL) as ErrorCause[]).map((value) => ({
                    value,
                    label: ERROR_CAUSE_LABEL[value],
                  }))}
                />
              </Form.Item>
              <Form.Item label="意图（可留空）">
                <Select
                  allowClear
                  value={intent}
                  onChange={setIntent}
                  options={(Object.keys(ERROR_INTENT_LABEL) as ErrorIntent[]).map((value) => ({
                    value,
                    label: ERROR_INTENT_LABEL[value],
                  }))}
                />
              </Form.Item>
            </div>
            <div className={styles.actions}>
              <Button onClick={() => closeModal()}>取消</Button>
              <Button
                type="primary"
                icon={<SaveOutlined />}
                onClick={() => void handleSave()}
                disabled={!rawText.trim() || !mediaKey || phase === 'saving'}
                loading={phase === 'saving'}
              >
                确认保存
              </Button>
            </div>
          </Form>
        )}
      </div>
    </Modal>
  )
}
