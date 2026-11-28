-- feedback recommendation for tpch_sf10, budget 25% (3.786 GB)
CREATE INDEX ON "lineitem" ("l_partkey", "l_suppkey");
CREATE INDEX ON "orders" ("o_orderdate");
