-- feedback recommendation for job, budget 50% (3.347 GB)
CREATE INDEX ON "movie_companies" ("movie_id");
CREATE INDEX ON "movie_info" ("movie_id");
CREATE INDEX ON "movie_keyword" ("keyword_id");
CREATE INDEX ON "aka_name" ("person_id");
CREATE INDEX ON "movie_info_idx" ("movie_id");
CREATE INDEX ON "cast_info" ("person_id");
CREATE INDEX ON "aka_title" ("movie_id");
CREATE INDEX ON "person_info" ("note");
CREATE INDEX ON "cast_info" ("note");
CREATE INDEX ON "movie_info_idx" ("info");
CREATE INDEX ON "title" ("title");
CREATE INDEX ON "cast_info" ("person_role_id");
