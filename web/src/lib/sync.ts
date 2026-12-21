/* Shared polling & sync state across useResource instances without breaking standalone hook tests. */
type Listener = () => void

let paused = false
let lastSyncedAt: Date | null = null
const listeners = new Set<Listener>()

function emit() {
  for (const listener of listeners) listener()
}

export function getSyncState() {
  return { paused, lastSyncedAt }
}

export function isPollingPaused() {
  return paused
}

export function setPollingPaused(next: boolean) {
  if (paused === next) return
  paused = next
  emit()
}

export function recordSyncSuccess() {
  lastSyncedAt = new Date()
  emit()
}

export function subscribeSync(listener: Listener) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}
