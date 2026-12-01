import type { PointProperties } from '$lib/types';

// Studies with no reported prevalence: the point data leaves Prevalence and PREV
// blank when there were fewer than 30 subjects (the only reason, per the PI; the
// row's footnote says so too). Their popup badge shows this label in a dark neutral
// color instead of a misleading 0%, followed by the reason.
export const NOT_REPORTED_LABEL = 'Not reported';
export const NOT_REPORTED_COLOR = '#262626';

// Shown to the right of the badge, at the surrounding row's font size (e.g. matching
// the Age Range / Syndrome lines). The note carries the whole gap: same as the space
// between the "Prevalence (%):" label and the badge (7.2px, measured), so the badge's
// own right margin is dropped when the note follows (NOT_REPORTED_BADGE_STYLE).
// HTML-escaped: inserted into popup HTML strings.
export function notReportedNoteHtml(): string {
  return '<span style="margin-left: 7.2px; color: #555;">(&lt;30 subj.)</span>';
}
export const NOT_REPORTED_BADGE_STYLE = ' margin-right: 0;';

/**
 * True for a study point whose prevalence wasn't reported: blank Prevalence text,
 * or the text "Not reported" (in case the source data starts writing it explicitly).
 */
export function isPrevalenceNotReported(props: Pick<PointProperties, 'prevalence'>): boolean {
  const text = (props.prevalence ?? '').trim();
  return text === '' || text.toLowerCase() === NOT_REPORTED_LABEL.toLowerCase();
}
