# ADR-0004: No fallback category, reserved names

- Status: Accepted (2026-11-12) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: design (D5, D7); resolved decision 5
- Context: A catch-all category such as `other` hides low-confidence notes and makes the corpus less trustworthy. The classifier should instead surface uncertainty for human review.
- Decision: There is no `other` or fallback category. When confidence is low the classifier records its best known category and may propose a new one. Names on the reserved list (`RESERVED_NAMES` in `db/models.py`, fixed in code since 2026-11-20, design row 58: `other,misc,miscellaneous,uncategorized,uncategorised,general,unknown,none`) are rejected by the validator, the API (422 `reserved_name`) and a DB `CHECK`. Seed categories are Journal, Article and VoiceIntake (kind `project`).
- Consequences:
  - Every note ends in a real category after human review; low confidence goes to the Low queue, proposals to the New queue.
  - Reviewers must make a decision for each note; there is no dumping ground.
  - The reserved list needs maintenance and is enforced in three places (validator, API, constraint).
  - Risk of many near-duplicate proposals is mitigated by showing existing names in the prompt, rejecting case-insensitive duplicates and human-gating every new category.
- Alternatives considered:
  - A single `other` bucket: rejected as above.
  - Auto-creating categories from proposals: rejected; a human accepts every new category.
