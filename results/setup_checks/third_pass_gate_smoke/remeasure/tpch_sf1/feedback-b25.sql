-- feedback recommendation for tpch_sf1, budget 25% (0.380 GB)
CREATE INDEX ON "lineitem" ("l_partkey", "l_suppkey");
CREATE INDEX ON "orders" ("o_orderdate");
CREATE INDEX ON "part" ("p_container");
