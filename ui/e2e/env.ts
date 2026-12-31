// SPDX-License-Identifier: AGPL-3.0-or-later
/** The UI under test; the API is proxied at `/api` on the same origin. */
export const BASE_URL = process.env.E2E_BASE_URL ?? 'http://127.0.0.1:8080'
