// What a poll does right now, as a pure function (tested in pollPlan.test.ts).
// `idleEveryMs`: how often to poll while the user is idle; null pauses the poll while idle.
// A one-shot request (everyMs null) is never idle-paused: the user asked for it.
export interface PollPlan {
  run: boolean // may a request go out now?
  intervalMs: number | null // the repeat interval to use now (null: none)
}

export function pollPlan(o: { idle: boolean; hidden: boolean; everyMs: number | null; idleEveryMs: number | null }): PollPlan {
  const slow = o.idle && o.everyMs !== null
  const intervalMs = slow ? o.idleEveryMs : o.everyMs
  return { run: !o.hidden && !(slow && o.idleEveryMs === null), intervalMs }
}
