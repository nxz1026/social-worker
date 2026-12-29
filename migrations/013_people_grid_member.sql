-- 013: 人员通讯录 category 新增「网格员」(grid_member)
ALTER TABLE people DROP CONSTRAINT IF EXISTS people_category_check;
ALTER TABLE people ADD CONSTRAINT people_category_check
    CHECK (category IN ('resident', 'staff', 'volunteer', 'partner', 'grid_member'));
