// Small status icons, so status never relies on colour alone.
// Inline SVG (not emoji): looks the same on every system and takes the text colour.

type Name = 'warn' | 'check' | 'down' | 'clock' | 'play' | 'stop'

const PATHS: Record<Name, string> = {
  // triangle with "!"
  warn: 'M8 1.5 15 14H1L8 1.5Zm0 4v4m0 2v1',
  check: 'M2.5 8.5 6 12l7.5-8',
  down: 'M8 2v11m-4.5-4.5L8 13l4.5-4.5',
  clock: 'M8 1.75a6.25 6.25 0 1 0 0 12.5A6.25 6.25 0 0 0 8 1.75ZM8 4.5V8l2.5 1.75',
  play: 'M5 3v10l8-5-8-5Z',
  // square outline: "ended", without saying finished or cancelled
  stop: 'M3.5 3.5h9v9h-9Z',
}

export default function Icon({ name, label }: { name: Name; label?: string }) {
  return (
    <svg
      className="ico"
      viewBox="0 0 16 16"
      width="1em"
      height="1em"
      fill={name === 'play' ? 'currentColor' : 'none'}
      stroke="currentColor"
      strokeWidth={name === 'play' ? 0 : 1.75}
      strokeLinecap="square"
      strokeLinejoin="miter"
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <path d={PATHS[name]} />
    </svg>
  )
}
