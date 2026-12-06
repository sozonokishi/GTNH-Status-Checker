# Dashboard style guide

Written 2026-12-06. The owner picked https://gtnhplanner.com/ as the look-and-feel reference. We write **our own CSS** in the same spirit; we do not copy their code or assets.

## Feel
A dark, slightly game-like tool. It has square corners, flat cool-grey surfaces and a single bright accent. Bevelled "Minecraft UI" edges are used sparingly, and pixel art stays crisp. Information is dense but calm.

## Palette (approximate, observed on the reference 2026-12-06)

| Role | Value |
|---|---|
| Page background | `#1b1d21` |
| Sunken (inputs, slot wells) | `#141517` |
| Surface (panels, cards) | `#25272c` |
| Raised (hovered and selected rows, buttons) | `#303238` |
| Hairline | `#3a3b40` |
| Strong line | `#4a4b52` |
| Text | `#f5f5f5` |
| Muted text | `#a3a3a3` |
| Accent (primary buttons, links, focus) | cyan `#22d3ee`; text on cyan is `#062026` |
| Good | green, e.g. `#4ade80` |
| Warn (stuck, unchanged) | amber, e.g. `#fbbf24` |
| Bad (drops, stale feed) | red, e.g. `#f87171` |

The old page's orange `#b66b49` can survive as a small brand mark only. It is not the banner.

## Shape and depth
- Border radius is 0 everywhere.
- **Bevel**, for buttons and slots: an inset light top-left plus a dark bottom-right, e.g. `box-shadow: inset 1px 1px 0 #4a4c54, inset -1px -1px 0 #17191d`. A primary button gets `inset 0 1px 0 rgba(255,255,255,.4)` instead.
- No drop shadows or gradients. The background may have a faint dot grid, like the reference canvas, at very low contrast.

## Type
- UI text: Inter, falling back to system-ui; body 14px, small labels 12px.
- **Pixel font** for headings, slot amounts and tooltips: Monocraft, which is SIL Open Font License. Bundle it locally and don't hotlink. Fall back to a monospace font.
- Numbers use tabular figures.

## Item and fluid slots (the core visual)
- **Square slot:** a sunken well with a bevel, and the icon centred at 32px, or 48px on the inventory grid. Use `image-rendering: pixelated`.
- **Amount** goes bottom-right in the pixel font, white with a 1px dark text shadow, as in-game: `36k`, `449M`, `5.6G`, `4.5P`. Use the in-game style k / M / G / T / P, at most 3 significant digits.
- Craftable with nothing stored shows **`Craft`** in the corner, as in the AE2 terminal.
- Fluids use the same slot, with the amount in mB in the same compact style.
- **Tooltip on hover or focus** (on long-press on touch) follows the in-game style:
  - near-black background with a 1px purple border (`#2a0b5c`-ish) and square corners;
  - line 1: the name, white;
  - line 2: the exact amount with separators, and "mB" for fluids;
  - line 3: muted text, e.g. "Craftable" and "Fluid";
  - last line: the mod name in blue italic, from the key prefix (e.g. `gregtech` becomes "GregTech"), when known.
- **Icons:** the owner is gathering them. Until they arrive, show a placeholder: a coloured square, with the colour derived from a hash of `item_key`, plus 1–2 initials in the pixel font.
- Lookup will be by `item_key` (items `name:damage`, fluids `fluid:name`), through a manifest.

## Components
- **Panel:** a surface background, a 1px hairline border and a small uppercase muted title row.
- **Buttons:**
  - primary: cyan with dark text;
  - secondary: raised grey with the bevel;
  - all with square corners and 12px text.
- **Highlights** keep their meaning colours (stuck amber/red, completed green, drops red) as a thin left border or a title colour, not as big coloured blocks.
- **Charts:** thin lines in cyan or blue on the surface, with hairline gridlines. No rounded caps.
