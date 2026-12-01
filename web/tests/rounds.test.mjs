import test from "node:test";
import assert from "node:assert/strict";
import { officialRounds } from "../lib/rounds.ts";

test("a retried session shows its decided attempt, not the earlier aborted one", () => {
  const rounds = [
    {id: 2, sessionDate: "2026-12-02", status: "aborted"},
    {id: 3, sessionDate: "2026-12-02", status: "decided"},
    {id: 1, sessionDate: "2026-12-01", status: "aborted"},
  ];
  assert.deepEqual(officialRounds(rounds).map(r => r.id), [3, 1]);
  const twoAborted = [{id: 4, sessionDate: "2026-12-03", status: "aborted"}, {id: 5, sessionDate: "2026-12-03", status: "aborted"}];
  assert.deepEqual(officialRounds(twoAborted).map(r => r.id), [5]);
});
