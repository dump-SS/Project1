import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import ErrorPhotoPreview from '@/components/ErrorPhotoPreview';
import { ApiError } from '@/services/http';
import {
  ERROR_CAUSE_LABEL,
  type ErrorRecord,
} from '@/services/errorBook';
import {
  createReviewAttemptId,
  fetchErrorReviewBatch,
  submitErrorReview,
  type ErrorReviewItem,
  type ErrorReviewMode,
} from '@/services/errorReview';
import { subjectLabels } from '@/styles/theme';
import styles from './index.module.css';

type PagePhase = 'loading' | 'load_error' | 'empty_today' | 'empty_extra' | 'review' | 'complete';
type CardPhase = 'front' | 'back' | 'submitting' | 'failed' | 'deleted';

interface Attempt {
  id: string;
  recallCorrect: boolean;
}

interface Summary {
  remembered: number;
  forgot: number;
}

const EMPTY_SUMMARY: Summary = { remembered: 0, forgot: 0 };

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : '请稍后重试';
}

function subjectLabel(subject?: string): string {
  if (!subject) return '全部学科';
  return (subjectLabels as Record<string, string>)[subject] ?? subject;
}

function hasReferenceAnswer(record: ErrorRecord): boolean {
  return Boolean(
    record.studentAnswer?.trim()
      || record.correctAnswer?.trim()
      || record.errorNote?.trim()
      || record.explanationSnapshot?.text?.trim(),
  );
}

export default function ErrorReviewPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const modeParam = searchParams.get('mode');
  const mode: ErrorReviewMode = modeParam === 'extra' ? 'extra' : 'today';
  const rawSubject = searchParams.get('subject');
  const subject = rawSubject && rawSubject !== 'ALL' ? rawSubject : undefined;

  const [phase, setPhase] = useState<PagePhase>('loading');
  const [items, setItems] = useState<ErrorReviewItem[]>([]);
  const [dueCount, setDueCount] = useState(0);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [remainingDue, setRemainingDue] = useState<number | null>(null);
  const [remainingDueFailed, setRemainingDueFailed] = useState(false);
  const batchVersionRef = useRef(0);

  const [index, setIndex] = useState(0);
  const [cardPhase, setCardPhase] = useState<CardPhase>('front');
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [summary, setSummary] = useState<Summary>(EMPTY_SUMMARY);

  useEffect(() => {
    const controller = new AbortController();
    const version = batchVersionRef.current + 1;
    batchVersionRef.current = version;
    setPhase('loading');
    setLoadError(null);
    setItems([]);
    setIndex(0);
    setSummary(EMPTY_SUMMARY);
    setCardPhase('front');
    setAttempt(null);
    setSubmitError(null);
    setRemainingDue(null);
    setRemainingDueFailed(false);

    fetchErrorReviewBatch({ mode, subject }, controller.signal)
      .then((batch) => {
        if (controller.signal.aborted || version !== batchVersionRef.current) return;
        setDueCount(batch.dueCount);
        setItems(batch.items);
        if (batch.items.length > 0) {
          setPhase('review');
        } else {
          setPhase(mode === 'today' ? 'empty_today' : 'empty_extra');
        }
      })
      .catch((err) => {
        if (controller.signal.aborted || version !== batchVersionRef.current) return;
        setLoadError(errorText(err));
        setPhase('load_error');
      });

    return () => controller.abort();
  }, [mode, subject, reloadToken]);

  useEffect(() => {
    if (phase !== 'complete') {
      setRemainingDue(null);
      setRemainingDueFailed(false);
      return;
    }
    const controller = new AbortController();
    setRemainingDue(null);
    setRemainingDueFailed(false);
    fetchErrorReviewBatch({ mode, subject }, controller.signal)
      .then((batch) => {
        if (!controller.signal.aborted) setRemainingDue(batch.dueCount);
      })
      .catch(() => {
        if (!controller.signal.aborted) setRemainingDueFailed(true);
      });
    return () => controller.abort();
  }, [phase, mode, subject]);

  useEffect(() => {
    setCardPhase('front');
    setAttempt(null);
    setSubmitError(null);
  }, [index]);

  const current = items[index];
  const completedCount = summary.remembered + summary.forgot;

  const returnToBook = () => {
    const params = new URLSearchParams();
    if (subject) params.set('subject', subject);
    const query = params.toString();
    navigate(`/knowledge${query ? `?${query}` : ''}`, { replace: true });
  };

  const startExtra = () => {
    const params = new URLSearchParams({ mode: 'extra' });
    if (subject) params.set('subject', subject);
    navigate(`/knowledge/review?${params.toString()}`);
  };

  const advance = () => {
    if (index + 1 >= items.length) {
      setPhase('complete');
      return;
    }
    setIndex((value) => value + 1);
  };

  const submitGrade = async (recallCorrect: boolean, existing?: Attempt) => {
    if (!current || cardPhase === 'submitting') return;
    const version = batchVersionRef.current;
    const nextAttempt = existing ?? { id: createReviewAttemptId(), recallCorrect };
    setAttempt(nextAttempt);
    setSubmitError(null);
    setCardPhase('submitting');
    try {
      await submitErrorReview(current.record.errorId, {
        recallCorrect: nextAttempt.recallCorrect,
        reviewAttemptId: nextAttempt.id,
      });
      if (version !== batchVersionRef.current) return;
      setSummary((prev) => nextAttempt.recallCorrect
        ? { ...prev, remembered: prev.remembered + 1 }
        : { ...prev, forgot: prev.forgot + 1 });
      advance();
    } catch (err) {
      if (version !== batchVersionRef.current) return;
      if (err instanceof ApiError && err.status === 404) {
        setCardPhase('deleted');
        return;
      }
      setSubmitError(errorText(err));
      setCardPhase('failed');
    }
  };

  const progress = items.length > 0 ? ((index + (phase === 'complete' ? 1 : 0)) / items.length) * 100 : 0;
  const modeLabel = mode === 'today' ? '今日到期' : '主动加练';

  return (
    <div className={styles.page}>
      <header className={styles.topbar}>
        <button type="button" className={styles.back} onClick={returnToBook}>
          返回题本
        </button>
        <div className={styles.titleRow}>
          <strong>题本复习</strong>
          <span>{modeLabel} · {subjectLabel(subject)}</span>
        </div>
        {phase === 'review' && items.length > 0 ? (
          <span className={styles.counter}>{index + 1} / {items.length}</span>
        ) : (
          <span className={styles.counter}>
            {phase === 'complete'
              ? (remainingDue !== null ? `剩余到期 ${remainingDue}` : '')
              : (dueCount > 0 ? `到期 ${dueCount}` : '')}
          </span>
        )}
      </header>

      <main className={styles.main}>
        {phase === 'review' && (
          <div className={styles.progress} aria-label={`进度 ${Math.round(progress)}%`}>
            <span style={{ width: `${Math.max(0, Math.min(100, progress))}%` }} />
          </div>
        )}

        {phase === 'loading' && (
          <section className={styles.stateCard}>
            <p className={styles.stateTitle}>正在取这一轮题…</p>
            <p className={styles.stateText}>题序进入本轮后固定，刷新页面会重新取一轮。</p>
          </section>
        )}

        {phase === 'load_error' && (
          <section className={styles.stateCard}>
            <p className={styles.stateTitle}>复习队列暂时无法加载</p>
            <p className={styles.stateText}>{loadError}</p>
            <div className={styles.actions}>
              <button type="button" className={styles.primary} onClick={() => setReloadToken((value) => value + 1)}>
                重新加载
              </button>
              <button type="button" className={styles.ghost} onClick={returnToBook}>
                返回题本
              </button>
            </div>
          </section>
        )}

        {phase === 'empty_today' && (
          <section className={styles.stateCard}>
            <p className={styles.stateTitle}>今天没有到期题</p>
            <p className={styles.stateText}>
              这个范围内今天没有到期题目。也可以主动加练一组，评分同样会记录并更新后续复习排期。
            </p>
            <div className={styles.actions}>
              <button type="button" className={styles.primary} onClick={startExtra}>
                加练一组
              </button>
              <button type="button" className={styles.ghost} onClick={returnToBook}>
                返回题本
              </button>
            </div>
          </section>
        )}

        {phase === 'empty_extra' && (
          <section className={styles.stateCard}>
            <p className={styles.stateTitle}>暂时没有可加练的题</p>
            <p className={styles.stateText}>这个范围内还没有题本记录。先录入几道题，再回来复习。</p>
            <div className={styles.actions}>
              <button type="button" className={styles.primary} onClick={returnToBook}>
                返回题本
              </button>
            </div>
          </section>
        )}

        {phase === 'complete' && (
          <section className={styles.stateCard}>
            <p className={styles.stateTitle}>这一轮结束</p>
            <div className={styles.summaryGrid}>
              <div>
                <strong>{completedCount}</strong>
                <span>已评分</span>
              </div>
              <div>
                <strong>{summary.remembered}</strong>
                <span>记住了</span>
              </div>
              <div>
                <strong>{summary.forgot}</strong>
                <span>没记住</span>
              </div>
            </div>
            {items.length > completedCount && (
              <p className={styles.stateText}>
                还有 {items.length - completedCount} 道未评分或已删除，不计入本轮完成。
              </p>
            )}
            <p className={styles.stateText}>
              {remainingDue !== null
                ? `当前还剩 ${remainingDue} 道到期。`
                : remainingDueFailed
                  ? '剩余到期数暂时无法读取，返回题本后会重新计算。'
                  : '正在读取剩余到期数…'}
            </p>
            <div className={styles.actions}>
              <button type="button" className={styles.primary} onClick={returnToBook}>
                返回题本
              </button>
            </div>
          </section>
        )}

        {phase === 'review' && current && (
          <article className={styles.card}>
            <div className={styles.cardMeta}>
              <span>{subjectLabel(current.record.subject)}</span>
              <span>到期日 {current.dueDate}</span>
              {current.record.errorCause && (
                <span>{ERROR_CAUSE_LABEL[current.record.errorCause]}</span>
              )}
            </div>

            {current.record.mediaKey && (
              <ErrorPhotoPreview mediaKey={current.record.mediaKey} alt="复习题目原图" />
            )}
            <p className={styles.question}>{current.record.rawText}</p>

            {cardPhase === 'front' && (
              <div className={styles.revealBox}>
                <p>先自己回想一遍，再看答案和讲解。</p>
                <button type="button" className={styles.primary} onClick={() => setCardPhase('back')}>
                  翻面看答案
                </button>
              </div>
            )}

            {cardPhase !== 'front' && (
              <div className={styles.answerArea}>
                {!hasReferenceAnswer(current.record) && (
                  <p className={styles.honestNote}>
                    这道题没有保存答案或讲解，只能按自己是否能回忆来判断。
                  </p>
                )}
                <section className={styles.answerBlock}>
                  <h2>我的作答</h2>
                  <p>{current.record.studentAnswer?.trim() || '没有记录你的作答。'}</p>
                </section>
                <section className={styles.answerBlock}>
                  <h2>正确答案</h2>
                  <p>{current.record.correctAnswer?.trim() || '没有保存正确答案。'}</p>
                </section>
                <section className={styles.answerBlock}>
                  <h2>错因备注</h2>
                  <p>{current.record.errorNote?.trim() || '没有保存错因备注。'}</p>
                </section>
                <section className={styles.answerBlock}>
                  <h2>讲解快照</h2>
                  <p>{current.record.explanationSnapshot?.text?.trim() || '没有保存讲解快照。'}</p>
                </section>
              </div>
            )}

            {cardPhase === 'back' && (
              <div className={styles.gradeRow}>
                <button type="button" className={styles.primary} onClick={() => void submitGrade(true)}>
                  记住了
                </button>
                <button type="button" className={styles.ghost} onClick={() => void submitGrade(false)}>
                  没记住
                </button>
              </div>
            )}

            {cardPhase === 'submitting' && (
              <p className={styles.stateText}>正在提交这次评分…</p>
            )}

            {cardPhase === 'failed' && attempt && (
              <div className={styles.errorBox}>
                <p>提交失败：{submitError}</p>
                <p>这道题本次评分已锁定为「{attempt.recallCorrect ? '记住了' : '没记住'}」，重试不会换 ID 或改评分。</p>
                <button
                  type="button"
                  className={styles.primary}
                  onClick={() => void submitGrade(attempt.recallCorrect, attempt)}
                >
                  重试提交
                </button>
              </div>
            )}

            {cardPhase === 'deleted' && (
              <div className={styles.errorBox}>
                <p>这道题已被删除或不可访问，无法评分。</p>
                <p>它不会计入本轮完成。</p>
                <button
                  type="button"
                  className={styles.primary}
                  onClick={advance}
                >
                  {index + 1 >= items.length ? '查看本轮小结' : '继续下一题'}
                </button>
              </div>
            )}
          </article>
        )}
      </main>
    </div>
  );
}
