// An aborted attempt can be retried inside the same pre-open window. Show one
// round per session: the non-aborted attempt if there is one, else the latest.
export function officialRounds<T extends { id: number; sessionDate: string; status: string }>(rounds: T[]): T[] {
  const best = new Map<string, T>();
  for (const r of rounds) {
    const cur = best.get(r.sessionDate);
    const rank = (x: T) => [x.status === "aborted" ? 0 : 1, Number(x.id)] as const;
    if (!cur) { best.set(r.sessionDate, r); continue; }
    const [a, b] = [rank(r), rank(cur)];
    if (a[0] > b[0] || (a[0] === b[0] && a[1] > b[1])) best.set(r.sessionDate, r);
  }
  const keep = new Set(best.values());
  return rounds.filter(r => keep.has(r));
}
