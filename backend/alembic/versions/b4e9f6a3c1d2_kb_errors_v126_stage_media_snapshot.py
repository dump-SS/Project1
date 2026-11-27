"""kb_errors 加 stage / media_key / explanation_snapshot_text（题本 v1.26.0）

题本契约先行（契约 v1.26.0）的三个落库点，全部**可空**：

- ``stage``：整理状态（ErrorRecordStage raw/organized）。NULL = 老记录，读时按
  「有错因或意图 → organized，否则 raw」推导（routes/error_book._derive_stage）。
  不限制查看/分组/复习，也不进 mastery 公式（D48 归因只看 error_cause）。
- ``media_key``：可选原图附件 key（≤512）。只存引用；保存前在路由层验证归属
  与存在性；原图删除不影响题面文字与复习结果（D55，禁止自动清图）。
- ``explanation_snapshot_text``：讲解快照纯文本（≤8000）。用户明确保存才写，
  覆盖不追加；不存对话消息 ID（D46）、不再送模型；随题本记录删除策略处理。

三向复验（AGENTS §四·六）：
- SQLite 空库 / 非空库均实测（tests/test_error_book_v126.py 迁移节 + 手工脚本）；
  三列同为「加可空列」，无 NOT NULL 违例、无同 batch 摘默认值问题（D13 教训不适用）。
- Postgres：本机无非生产 PG 环境（上线冻结，Neon 分支不可用）→ 按派单标红，
  分析：三列均 nullable 无默认值，ADD COLUMN 属 PG 元数据操作，无 BIGINT 溢出 /
  BOOLEAN 默认值 / 约束语义类风险（a91f4c2d7e03 事故的两类缺陷都不在本迁移的
  形状里）；解冻后按 §四·六 Neon 流程补跑。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b4e9f6a3c1d2"
down_revision: Union[str, None] = "a7c3e91b2d4f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("kb_errors") as batch:
        batch.add_column(sa.Column("stage", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("media_key", sa.String(length=512), nullable=True))
        batch.add_column(sa.Column("explanation_snapshot_text", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kb_errors") as batch:
        batch.drop_column("explanation_snapshot_text")
        batch.drop_column("media_key")
        batch.drop_column("stage")
