-- sized recommendation for tpch_sf10, budget 10% (1.514 GB)
CREATE INDEX ON "lineitem" ("l_partkey");
CREATE INDEX ON "partsupp" ("ps_suppkey");
CREATE INDEX ON "orders" ("o_custkey");
