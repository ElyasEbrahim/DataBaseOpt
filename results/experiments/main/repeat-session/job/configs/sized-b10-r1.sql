-- sized recommendation for job, budget 10% (0.669 GB)
CREATE INDEX ON "movie_companies" ("movie_id");
CREATE INDEX ON "movie_info" ("movie_id");
CREATE INDEX ON "keyword" ("keyword", "id");
CREATE INDEX ON "movie_keyword" ("keyword_id", "movie_id");
CREATE INDEX ON "aka_name" ("person_id");
CREATE INDEX ON "complete_cast" ("movie_id", "status_id");
CREATE INDEX ON "movie_info_idx" ("movie_id");
CREATE INDEX ON "person_info" ("person_id");
CREATE INDEX ON "aka_title" ("movie_id");
CREATE INDEX ON "movie_keyword" ("movie_id");
CREATE INDEX ON "movie_companies" ("company_id");
CREATE INDEX ON "title" ("production_year");
CREATE INDEX ON "title" ("title");
