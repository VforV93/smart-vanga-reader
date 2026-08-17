/**
 * Ergonomic re-exports of the OpenAPI-generated component schemas.
 *
 * The generated file (`api.generated.ts`) is the source of truth —
 * regenerate with `npm run codegen` after editing
 * `apps/api/svr_api/schemas.py`. This file wraps
 * `components["schemas"]["Foo"]` in named exports so the rest of the
 * app can import `JobStatus` without going through the paths tree.
 */

import type { components } from "./api.generated";

type S = components["schemas"];

export type JobState = S["JobState"];
export type JobProgress = S["JobProgress"];
export type JobError = S["JobError"];
export type JobStatus = S["JobStatus"];
export type ChapterMeta = S["ChapterMeta"];
export type ModelInfo = S["ModelInfo"];
export type Manifest = S["Manifest"];
export type Page = S["Page"];
export type Panel = S["Panel"];
export type TextBox = S["TextBox"];
export type Box = S["Box"];
export type CreateChapterRequest = S["CreateChapterRequest"];

/* Browsing MangaPlus: search → chapter list → submit. */
export type TitleSummary = S["TitleSummary"];
export type SearchResponse = S["SearchResponse"];
export type ChapterSummary = S["ChapterSummary"];
export type TitleChaptersResponse = S["TitleChaptersResponse"];

/** ErrorCode is a Literal union in schemas.py — extract it for JobError. */
export type ErrorCode = JobError["code"];

/** RevealClass is likewise a Literal union — extract it for TextBox. */
export type RevealClass = TextBox["cls"];
