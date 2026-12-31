# ADR-0020: End-to-end validation runs on a fresh throwaway stack, not on the live stack and the recorder

- Status: Accepted (2026-11-22) · Supersedes: — · Change: add-voiceintake-initial-scope · Round: 12 Q1 and Q2, 14 Q1 and Q2, 15 Q1 to Q3; UAT M4 step 1 (design rows 63, 74, 76, 77)
- Context: Task 10.2 was written before M1 as a real run: a fresh `docker compose up`, a backfill, the recorder plugged in, every recording reviewed, a trace, and a re-plug with zero copies. By M4 the live stack held the user's real data, and its recorder files had been archived at M1, so a fresh start there would have cost the reviews. The user wanted "a controlled env build from scratch to validate that the stack behaves correctly under standard conditions", with no live device, and one definition shared by CI and the gate "with no potential for drift".
- Decision: `make fresh-run` (`deploy/fresh-run.sh`) is the end-to-end check, and the CI `e2e` job and the gate both run it. It builds the throwaway project `voiceintake-fresh` from scratch (ADR-0018): empty database, migrations from zero, the real Parakeet STT, and the fake classifier (ADR-0017, so no Anthropic call). It then:
  - backfills a committed recording and lets the worker transcribe it;
  - transfers it again from a fake recorder, together with a cut of it and two more of the user's own short recordings (one duplicate, archived and given its `device_path`, which the transcript's front matter follows; three copies);
  - waits until all four are transcribed and tagged, checks the transfer's trace in `traces.jsonl`, and transfers again (zero copies);
  - runs `make test-live` and `make e2e` against the stack, then a guarded Playwright suite (`ui/e2e/fresh/`) that checks the real transcripts and reviews them through the UI;
  - and `make walkthrough` follows on its own stack with synthetic notes. `FRESH_KEEP=1` leaves the stack up for a look.

  The live stack and the recorder are not part of the gate. The user signs the UAT off on these automated runs.
- Consequences:
  - The same script runs on every pull request and at the gate, so a green `e2e` job is the M4 end-to-end result.
  - The recorder's mount, the host trigger and the first model download into the live volume are no longer exercised by any gate. They were last checked by hand at M1 and M2, and the runbook covers them.
  - Three of the user's own recordings are in `tests/fixtures/audio/`, and so in the git history and in CI (design row 76); the walkthrough's notes stay synthetic.
  - The run is about 80 s locally with warm images and model cache, longer on a cold CI runner, inside the job's 45-minute limit.
- Alternatives considered:
  - The original 10.2 on the live stack with the recorder: it tests the user's real path, but it does not repeat from scratch and it puts real data at risk.
  - A wipe-and-restore of the live database for a true cold start: it costs or risks the existing reviews, for a cold start the throwaway stack already gives.
  - Separate scripts for CI and the gate: they drift apart.
