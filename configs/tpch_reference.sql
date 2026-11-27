-- Lets TPC-H Q17 and Q20 finish so every query has a reference result.
-- This is a verification aid, not a recommended index configuration.
CREATE INDEX reference_lineitem_part_supp ON lineitem (l_partkey, l_suppkey);
