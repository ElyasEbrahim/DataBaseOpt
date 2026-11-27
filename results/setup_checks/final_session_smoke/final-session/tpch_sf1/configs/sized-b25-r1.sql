-- sized recommendation for tpch_sf1, budget 25% (0.380 GB)
CREATE INDEX ON "lineitem" ("l_partkey", "l_suppkey");
CREATE INDEX ON "partsupp" ("ps_suppkey");
CREATE INDEX ON "orders" ("o_custkey", "o_orderdate", "o_orderkey");
CREATE INDEX ON "part" ("p_size");
CREATE INDEX ON "lineitem" ("l_suppkey", "l_shipdate");
CREATE INDEX ON "part" ("p_name");
CREATE INDEX ON "part" ("p_brand", "p_container");
CREATE INDEX ON "lineitem" ("l_shipdate");
CREATE INDEX ON "orders" ("o_orderdate");
CREATE INDEX ON "lineitem" ("l_receiptdate");
