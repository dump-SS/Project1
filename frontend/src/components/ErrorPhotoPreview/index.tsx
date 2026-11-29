/** 题本原图预览：取回失败只降级提示，不影响题目文字。 */
import { useEffect, useState } from 'react'
import { fetchMedia } from '@/services/fMedia'
import styles from './index.module.css'

interface ErrorPhotoPreviewProps {
  mediaKey?: string | null
  alt?: string
}

export default function ErrorPhotoPreview({
  mediaKey,
  alt = '错题原图',
}: ErrorPhotoPreviewProps) {
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    if (!mediaKey) {
      setUrl(null)
      setFailed(false)
      return
    }
    const controller = new AbortController()
    let objectUrl: string | null = null
    setUrl(null)
    setFailed(false)
    fetchMedia(mediaKey, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true)
      })
    return () => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [mediaKey])

  if (!mediaKey) return null
  if (failed) {
    return <div className={styles.note}>原图已删除或不可用，题目文字仍可读</div>
  }
  if (!url) return <div className={styles.note}>原图加载中…</div>

  return (
    <figure className={styles.figure}>
      <img src={url} alt={alt} />
      <figcaption>原图</figcaption>
    </figure>
  )
}
