// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Bucket } from '../helpers'

// Shared by the real-speech specs (task 10.11). The four recordings are the user's own notes (tests/fixtures/README.md):
// nothing here, and no spec, reads or prints their words. Expectations come from the API and from this table.

/** The recordings `deploy/fresh-run.sh` puts on the stack, by the recorder-style name it gives them. */
export const RECORDINGS = ['261107_1220.mp3', '261107_1300.mp3', '261120_1222.mp3', '261120_1302.mp3'] as const

/**
 * The review queue each recording lands in. The fake model answers every transcript it has no fixture for with the
 * first category at confidence 0.5, which is the Low bucket (below TAG_T_HIGH). Open question: canned classifications
 * for these recordings (a High, a Low and a New one) need the fake model to find a recording by something other than
 * its transcript text, which a real-STT run cannot supply.
 */
export const EXPECTED_BUCKET: Record<(typeof RECORDINGS)[number], Bucket> = {
  '261107_1220.mp3': 'low',
  '261107_1300.mp3': 'low',
  '261120_1222.mp3': 'low',
  '261120_1302.mp3': 'low',
}

/** What each decision spec does to which recording. */
export const ACCEPTED = '261107_1220.mp3'
export const CHANGED = '261107_1300.mp3'
export const DISCARDED = '261120_1222.mp3'
