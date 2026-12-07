"""Cognee 数据集命名与检索权重常量（SSOT）。

供 api/ 与 scripts/ 共用，避免跨层硬编码字符串与魔数。
"""

# 照片台账数据集名称：每张照片一条纯文本（日期/项目/活动/文件名/原名）
PHOTO_LEDGER_DATASET = "照片台账"

# 照片台账检索评分：命中问句原文（多半是落盘文件名）压过项目数据集的近似块
PHOTO_LEDGER_EXACT_SCORE = 0.95
PHOTO_LEDGER_BASE_SCORE = 0.85
