// After an action removes the button's row, keyboard focus would fall to the page; send it to the "N hidden" line instead.
// A row's button removed the row: focus the next row's icon button, else the previous one, else the panel's "Manage" link.
export function refocusSibling(btn: HTMLElement) {
  const li = btn.closest('li')
  const near = li?.nextElementSibling ?? li?.previousElementSibling
  const fallback = btn.closest('section')?.querySelector<HTMLElement>('.group-link')
  window.setTimeout(() => (near?.querySelector<HTMLElement>('.icobtn') ?? fallback)?.focus(), 60)
}

export function refocus(btn: HTMLElement | null, selector: string) {
  window.setTimeout(() => {
    if (btn && btn.isConnected) return
    document.querySelector<HTMLElement>(selector)?.focus()
  }, 60)
}

