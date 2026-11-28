-- sized recommendation for tpch_sf10, budget 25% (3.786 GB)
CREATE INDEX ON "lineitem" ("l_partkey", "l_suppkey");
CREATE INDEX ON "partsupp" ("ps_suppkey");
CREATE INDEX ON "orders" ("o_custkey");
CREATE INDEX ON "lineitem" ("l_suppkey", "l_shipdate");
CREATE INDEX ON "lineitem" ("l_shipdate");
CREATE INDEX ON "orders" ("o_orderdate");
CREATE INDEX ON "lineitem" ("l_receiptdate");
