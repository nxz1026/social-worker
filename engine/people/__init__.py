"""人员通讯录引擎包（向后兼容原 ``engine/people.py`` 全部导出）。

模块划分：
  - ``common.py``    常量、``Actor`` / ``PeopleError``、校验、权限范围与序列化
  - ``queries.py``   列表检索、统计、查重与全局预警汇总
  - ``crud.py``      新增、编辑、状态流转、物理删除与明文号码查看
  - ``relations.py`` 详情聚合、互动记录、活动关联与重复合并
  - ``io.py``        CSV / Excel 预览导入与公式防护导出
"""
from __future__ import annotations

from .common import (
    ACTIVITY_ROLES,
    CATEGORIES,
    CATEGORY_LABELS,
    EDIT_FIELDS,
    MAX_IMPORT_ROWS,
    MAX_NAME,
    MAX_NOTE,
    MAX_PAGE,
    MAX_TAG_LEN,
    MAX_TAGS,
    MAX_TEXT,
    SETTABLE_STATUSES,
    STATUS_LABELS,
    STATUSES,
    Actor,
    PeopleError,
    can_read_projects,
    can_write_projects,
    digits,
    distinct_projects,
    get_person_row,
    initials,
    mask_phone,
    normalize_category,
    serialize,
)
from .crud import (
    create_person,
    delete_person,
    reveal_phone,
    set_status,
    update_person,
)
from .io import (
    EXPORT_COLUMNS,
    export_csv,
    import_people,
    parse_table,
)
from .queries import (
    due_summary,
    find_duplicates,
    list_people,
    stats,
)
from .relations import (
    add_note,
    delete_note,
    link_activity,
    list_notes,
    list_person_activities,
    merge_people,
    people_of_activity,
    person_detail,
    unlink_activity,
    update_note,
)

__all__ = [
    "ACTIVITY_ROLES",
    "CATEGORIES",
    "CATEGORY_LABELS",
    "EDIT_FIELDS",
    "EXPORT_COLUMNS",
    "MAX_IMPORT_ROWS",
    "MAX_NAME",
    "MAX_NOTE",
    "MAX_PAGE",
    "MAX_TAG_LEN",
    "MAX_TAGS",
    "MAX_TEXT",
    "SETTABLE_STATUSES",
    "STATUS_LABELS",
    "STATUSES",
    "Actor",
    "PeopleError",
    "add_note",
    "can_read_projects",
    "can_write_projects",
    "create_person",
    "delete_note",
    "delete_person",
    "digits",
    "distinct_projects",
    "due_summary",
    "export_csv",
    "find_duplicates",
    "get_person_row",
    "import_people",
    "initials",
    "link_activity",
    "list_notes",
    "list_people",
    "list_person_activities",
    "mask_phone",
    "merge_people",
    "normalize_category",
    "parse_table",
    "people_of_activity",
    "person_detail",
    "reveal_phone",
    "serialize",
    "set_status",
    "stats",
    "unlink_activity",
    "update_note",
    "update_person",
]
