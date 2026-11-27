-- greedy recommendation for job, budget 25% (1.674 GB)
CREATE INDEX ON "movie_companies" ("movie_id");
CREATE INDEX ON "movie_info" ("movie_id");
CREATE INDEX ON "keyword" ("keyword", "id");
CREATE INDEX ON "movie_keyword" ("keyword_id", "movie_id");
CREATE INDEX ON "cast_info" ("movie_id");
CREATE INDEX ON "movie_link" ("movie_id");
CREATE INDEX ON "aka_name" ("person_id");
CREATE INDEX ON "complete_cast" ("movie_id", "status_id");
CREATE INDEX ON "movie_info_idx" ("movie_id");
CREATE INDEX ON "person_info" ("person_id");
CREATE INDEX ON "aka_title" ("movie_id");
CREATE INDEX ON "movie_keyword" ("movie_id");
CREATE INDEX ON "company_name" ("country_code", "id");
CREATE INDEX ON "title" ("title");
CREATE INDEX ON "company_name" ("name");
CREATE INDEX ON "movie_info_idx" ("info");
