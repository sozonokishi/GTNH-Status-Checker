// Minecraft formatting codes in item names, e.g. "§516384k§r ME Storage Cell".
// "§" + one character: 0-9 / a-f set a colour, k-o set a style, r resets.
// Show them the way the game does; strip them for search, sort and screen readers.

const COLOURS: Record<string, string> = {
  '0': '#000000', '1': '#0000aa', '2': '#00aa00', '3': '#00aaaa',
  '4': '#aa0000', '5': '#aa00aa', '6': '#ffaa00', '7': '#aaaaaa',
  '8': '#555555', '9': '#5555ff', a: '#55ff55', b: '#55ffff',
  c: '#ff5555', d: '#ff55ff', e: '#ffff55', f: '#ffffff',
}

const CODE = /§[0-9a-fk-or]/gi

export function plain(text: string): string {
  return text.replace(CODE, '').replace(/§/g, '').trim()
}

interface Run {
  text: string
  colour?: string
  bold?: boolean
  italic?: boolean
  underline?: boolean
  strike?: boolean
}

function runs(text: string): Run[] {
  const out: Run[] = []
  let cur: Run = { text: '' }
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (ch === '§' && i + 1 < text.length) {
      const code = text[++i].toLowerCase()
      if (cur.text) out.push(cur)
      const next: Run = { ...cur, text: '' }
      if (COLOURS[code]) Object.assign(next, { colour: COLOURS[code], bold: false, italic: false, underline: false, strike: false })
      else if (code === 'l') next.bold = true
      else if (code === 'o') next.italic = true
      else if (code === 'n') next.underline = true
      else if (code === 'm') next.strike = true
      else if (code === 'r') Object.assign(next, { colour: undefined, bold: false, italic: false, underline: false, strike: false })
      // 'k' (obfuscated, scrambling text) is shown as normal text
      cur = next
    } else cur.text += ch
  }
  if (cur.text) out.push(cur)
  return out
}

export function McText({ text }: { text: string }) {
  if (!text.includes('§')) return <>{text}</>
  return (
    <>
      {runs(text).map((r, i) => (
        <span
          key={i}
          style={{
            color: r.colour,
            fontWeight: r.bold ? 700 : undefined,
            fontStyle: r.italic ? 'italic' : undefined,
            textDecoration: [r.underline && 'underline', r.strike && 'line-through'].filter(Boolean).join(' ') || undefined,
          }}
        >
          {r.text}
        </span>
      ))}
    </>
  )
}
