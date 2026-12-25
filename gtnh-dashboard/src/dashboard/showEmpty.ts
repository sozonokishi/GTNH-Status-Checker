// The "Out-of-stock craftables" tick box, remembered per browser. On unless the user turned it off.
// Wrapped like prefs.ts: private mode, full storage or a junk value never crash the page (the box is then on).
export const SHOW_EMPTY_KEY = 'gtnh.inv.showEmpty.v1'

export function readShowEmpty(): boolean {
  try {
    return window.localStorage.getItem(SHOW_EMPTY_KEY) !== 'false'
  } catch {
    return true
  }
}

export function writeShowEmpty(on: boolean): void {
  try {
    window.localStorage.setItem(SHOW_EMPTY_KEY, String(on))
  } catch {
    // not saved: the choice only lasts until the page is closed
  }
}
