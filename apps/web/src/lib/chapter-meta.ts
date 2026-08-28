/**
 * What a chapter calls itself, worked out from what the user opened.
 *
 * Three sources, in order of trust. `ComicInfo.xml` is the metadata file
 * that Comic Rack and its descendants write into a CBZ, and when it is
 * there it is authoritative. Below it sits whatever the caller already
 * knew — a chapter opened from the library is inside a folder that names
 * the series, and its catalogue row was parsed with that name in front
 * of it, which is strictly more than the file's own name says. Last is
 * the name itself, parsed the way comic libraries have always parsed
 * one: strip the scanlation cruft, find a chapter marker, call whatever
 * came before it the series.
 *
 * These are labels. Nothing downstream keys on them — the job is named
 * by the hashes of its pages — so a name that parses oddly costs the
 * user a wrong caption in "recently viewed", not a broken chapter.
 */

import type { ChapterMeta } from "@/types/api";

/**
 * What the caller knows about a chapter before its bytes are opened.
 *
 * Every field may be absent, and an absent field means "no opinion" —
 * the filename parse fills it in. Only the library has one of these;
 * a file dropped on the home page has nothing around it to know from.
 */
export interface ChapterHint {
  series: string | null;
  chapter: string | null;
  title: string | null;
}

/**
 * The best name we can give a chapter before reading anything inside it.
 * `ComicInfo.xml` may still overrule this — see {@link parseComicInfo}.
 */
export function chapterMeta(
  filename: string,
  hint: ChapterHint | null
): ChapterMeta {
  const parsed = parseChapterName(filename);
  return {
    series: hint?.series || parsed.series,
    chapter: hint?.chapter || parsed.chapter,
    title: hint?.title ?? parsed.title,
    filename,
  };
}

/** Groups a scanlation adds to a filename and a reader should drop. */
const NOISE_GROUPS = /\([^)]*\)|\[[^\]]*\]/g;

/** Volume markers: `v1`, `vol.2`, `volume 03`. Dropped, not reported. */
const VOLUME = /\b(?:v|vol|volume)\.?\s*\d+\b/gi;

/**
 * Chapter markers, most explicit first. Each captures the number, which
 * may be decimal (`7.5`) or a range (`10-12`) for a merged release.
 */
const NUMBER = String.raw`\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?`;
const CHAPTER_PATTERNS = [
  new RegExp(String.raw`\bchapter\.?\s*(${NUMBER})`, "i"),
  new RegExp(String.raw`\bch\.?\s*(${NUMBER})`, "i"),
  new RegExp(String.raw`\bc\.?\s*(${NUMBER})\b`, "i"),
  new RegExp(String.raw`#\s*(${NUMBER})`),
  // A bare trailing number, the most common shape of all: "Berserk 12".
  new RegExp(String.raw`(?:^|[\s_-])(${NUMBER})\s*$`),
];

/**
 * Parse a `ComicInfo.xml` document, or return `null` if it has nothing
 * usable. A malformed file is not worth surfacing: `base` — what the
 * name and the caller between them already said — is a perfectly good
 * answer, and it is also what fills in the fields the file leaves out.
 */
export function parseComicInfo(xml: string, base: ChapterMeta): ChapterMeta | null {
  let doc: Document;
  try {
    doc = new DOMParser().parseFromString(xml, "application/xml");
  } catch {
    return null;
  }
  if (doc.querySelector("parsererror")) return null;

  const field = (tag: string): string => {
    const el = doc.querySelector(tag);
    return el?.textContent?.trim() ?? "";
  };
  const series = field("Series");
  const chapter = field("Number");
  if (!series && !chapter) return null;

  return {
    series: series || base.series,
    chapter: chapter || base.chapter,
    title: field("Title") || base.title,
    filename: base.filename,
  };
}

/**
 * Series, chapter and title read out of a file or folder name.
 *
 * `{...}` groups survive: libraries use them to disambiguate two series
 * with the same name, so they are part of what the thing is called,
 * unlike the `(...)` and `[...]` groups that carry the group, year and
 * resolution.
 */
export function parseChapterName(filename: string): {
  series: string;
  chapter: string;
  title: string | null;
} {
  // The extension must start with a letter, or a folder called
  // "Berserk 7.5" would lose the half-chapter it is named after.
  const stem = filename.replace(/\.[a-z][a-z0-9]{0,4}$/i, "");
  const cleaned = tidy(stem.replace(NOISE_GROUPS, " ").replace(VOLUME, " "));

  for (const pattern of CHAPTER_PATTERNS) {
    const match = pattern.exec(cleaned);
    if (!match) continue;
    const series = tidy(cleaned.slice(0, match.index));
    // Whatever follows the number, minus the dash that usually
    // introduces it, is the chapter's own title.
    const title = tidy(
      cleaned.slice(match.index + match[0].length).replace(/^[\s_-]+/, "")
    );
    // A number with nothing before it is the whole name — it names the
    // chapter, and the series is unknown rather than empty.
    if (!series) break;
    return { series, chapter: normaliseNumber(match[1]), title: title || null };
  }

  // No chapter marker anywhere: treat the name as the series and let the
  // chapter default, which is what a single loose folder usually is.
  return { series: cleaned || filename, chapter: "1", title: null };
}

/** Collapse the separators a filename uses into ordinary spaces. */
function tidy(text: string): string {
  return (
    text
      .replace(/_+/g, " ")
      // A dot only separates when a digit isn't waiting behind it.
      // "Naruto.v12.c045" is three fields; "c007.5" is one number, and
      // splitting it turns a half-chapter into chapter 7 titled "5".
      .replace(/\.(?!\d)/g, " ")
      .replace(/\s+/g, " ")
      .replace(/^[\s-]+|[\s-]+$/g, "")
  );
}

/** "007" reads as "7"; "7.50" keeps its point but loses the padding. */
function normaliseNumber(raw: string): string {
  const compact = raw.replace(/\s*-\s*/, "-");
  return compact.replace(/\b0+(\d)/g, "$1");
}

/** "Naruto, chapter 12" — one line naming what is about to open. */
export function describeChapter(meta: ChapterMeta): string {
  const head = `${meta.series}, chapter ${meta.chapter}`;
  return meta.title ? `${head}: ${meta.title}` : head;
}
