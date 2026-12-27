// The two-column table as lines, and the small texts around it.
import { expect } from 'claude-code/testing'
import { autocompactText, clockTime, memoryDocument, pathTail, pillLabel, resolveHref, shiftDocument, tabLabels, toJumpTarget } from './display'
import { fmt } from './register'
import { CLOSE_ROW_AFTER, cutName, deferredLine, fitLabelWidth, formatParts, formatRow, headerLine, isStaticEstimate, labelWidthFor, sumLine, visibleRows } from './table-view'
import { test } from './lab.kit'

type Any = any
const node = (key: string, label: string, children: Any[] = [], more: Any = {}): Any => ({ key, label, static: 0, active: 0, calls: 0, isInferred: false, children, ...more })
const group = (count: number, key = 'skill', label = 'Skills') => node(key, label, Array.from({ length: count }, (_, index) => node(`${key}/i${index}`, `i${index}`, [], { static: 10 })), { static: 10 * count })
const table = (...nodes: Any[]): Any => ({ nodes, total: 100, scale: 1 })
const all = () => true

test('numbers read short', () => {
  expect([950, 999, 1_000, 1_250, 48_000, -1_500].map(fmt)).toEqual(['950', '999', '1.0k', '1.3k', '48.0k', '-1.5k'])
})

test('groups open to their items, long lists end in a closing row', () => {
  const rows = (count: number, limit?: number) => visibleRows(table(group(count)), all, limit)
  expect(visibleRows(table(group(3)), () => false).map(row => row.kind)).toEqual(['group'])
  expect(rows(3).map(row => row.key)).toEqual(['skill', 'skill/i0', 'skill/i1', 'skill/i2'])
  expect(CLOSE_ROW_AFTER).toBe(8)
  expect(rows(8).at(-1)?.kind).toBe('item')
  expect(rows(9).at(-1)).toMatchObject({ kind: 'close', key: 'skill#close', groupKey: 'skill', static: 0 })
  expect(rows(9, 3)).toHaveLength(4)
  expect(visibleRows(table(node('system', 'System')), all)[0]).toMatchObject({ hasChildren: false, isOpen: false })
})

test('memory files show their path tail and keep the path; a folded remainder is no file', () => {
  const rows = visibleRows(table(node('memory', 'Memory files', [node('memory//h/me/.claude/rules/a.md', '/h/me/.claude/rules/a.md'), node('memory#rest', '… 3 more', [], { isRest: true })])), all)
  expect(rows[1]).toMatchObject({ label: '…/rules/a.md', source: '/h/me/.claude/rules/a.md' })
  expect(rows[2]).toMatchObject({ label: '… 3 more' })
  expect(rows[2]?.source).toBeUndefined()
})

test('an open group says its order where the whole note fits', () => {
  const head = (count: number, width: number) => formatParts(visibleRows(table(group(count)), all)[0]!, fmt, width).label.trim()
  expect(head(2, 30)).toBe('Skills · largest first')
  expect(head(2, 24)).toBe('Skills · largest first') // just fits after its marker
  expect(head(2, 23)).toBe('Skills')
  expect(head(1, 30)).toBe('Skills')
  expect(formatRow(visibleRows(table(group(2)), () => false)[0]!, fmt)).not.toContain('largest')
  expect(formatRow(visibleRows(table(group(9)), all).at(-1)!, fmt)).toBe('▴ Skills')
})

test('markers tell what opens; numbers line up under the heads', () => {
  const row = (more: Any): Any => ({ kind: 'item', key: 'k', groupKey: 'g', label: 'name', static: 0, active: 1_500, calls: 7, isInferred: true, hasChildren: false, isOpen: false, ...more })
  const marker = (more: Any) => formatParts(row(more), fmt).marker
  expect([marker({}), marker({ opens: true }), marker({ opens: true, isOpen: true }), marker({ kind: 'close' }), marker({ kind: 'group' }), marker({ kind: 'group', hasChildren: true }), marker({ kind: 'group', hasChildren: true, isOpen: true })])
    .toEqual(['  · ', '  ▸ ', '  ▾ ', '▴ ', '  ', '▸ ', '▾ '])
  const line = formatRow(row({ label: 'n'.repeat(80), static: 200 }), fmt, 30)
  expect(line).toBe(`  · ${'n'.repeat(26)}${'200'.padStart(9)}${'1.5k'.padStart(9)} ×7 ~`)
  expect(formatRow(row({}), fmt, 30)).toContain(`${'—'.padStart(9)}${'1.5k'.padStart(9)}`)
  expect(headerLine('tokens', 30)).toBe(`${'tokens'.padEnd(30)}${'static'.padStart(9)}${'active'.padStart(9)}`)
  expect(cutName(row({ label: 'x'.repeat(26) }), 30)).toBeUndefined()
  expect(cutName(row({ label: 'x'.repeat(27) }), 30)).toBe('x'.repeat(27))
  expect(deferredLine('MCP tools (deferred)', 9_000, fmt, 30)).toBe(`□ ${'MCP tools (deferred)'.padEnd(28)}${'9.0k'.padStart(9)} (outside window)`)
  expect(deferredLine('d'.repeat(60), 9_000, fmt, 30).indexOf('9.0k')).toBe(35)
})

test('the name column fits the pane, or stands where it was dragged, within bounds', () => {
  expect([35, 50, 86, 200].map(fitLabelWidth)).toEqual([20, 24, 60, 60])
  expect(labelWidthFor(null, 50)).toBe(24)
  expect([3, 8, 33, 60, 99].map(width => labelWidthFor(width, 50))).toEqual([8, 8, 33, 60, 60])
})

test('the sum line owns up to estimates', () => {
  const one = table(node('a', 'A', [], { static: 30, active: 70 }))
  expect(sumLine(one, fmt)).toBe('sum 100 of 100 used · active ≈ chars÷4')
  expect(sumLine({ ...one, scale: 0.256 }, fmt)).toContain(', scaled ×0.26 to fit Messages')
  expect(sumLine(one, fmt, true)).toContain("static ≈ est. until the turn's full count")
  expect([isStaticEstimate({ detail: 'summary' }), isStaticEstimate({ detail: 'full' }), isStaticEstimate({ detail: 'summary', itemsDetail: 'full' })]).toEqual([true, false, false])
})

test('links go where the setting says, on every kind of path', () => {
  const win = 'C:\\Users\\me\\My Rules\\#1 100%.md'
  expect(resolveHref(win, undefined, 'claudectl')).toBe('claudectl://open/C:/Users/me/My%20Rules/%231%20100%25.md')
  expect(resolveHref(win, undefined, 'os')).toBe('file:///C:/Users/me/My%20Rules/%231%20100%25.md')
  expect(resolveHref(win, 12, 'vscode')).toBe('file:///C:/Users/me/My%20Rules/%231%20100%25.md')
  expect(resolveHref('/home/me/a b.md', undefined, 'claudectl')).toBe('file:///home/me/a%20b.md')
  expect(resolveHref('/home/me/a?b.md', undefined, 'os')).toBe('file:///home/me/a%3Fb.md')
  expect(resolveHref('/x/\uD800y.md', undefined, 'os')).toBe('file:///x/%EF%BF%BDy.md') // a broken name never throws
  expect(resolveHref('/x/\u{1F600}.md', undefined, 'os')).toBe('file:///x/%F0%9F%98%80.md')
  expect(['os', 'claudectl', 'vscode', 'nope', undefined].map(toJumpTarget)).toEqual(['os', 'claudectl', 'vscode', 'os', 'os'])
})

test('paths keep their telling end', () => {
  expect(pathTail('C:\\Users\\me\\.claude\\rules\\a.md')).toBe('…/rules/a.md')
  expect(pathTail('/a/b/c.md')).toBe('…/b/c.md')
  expect(pathTail('b/c.md')).toBe('b/c.md')
})

test('the head\'s texts shorten a step at a time and never cut a number', () => {
  expect([80, 21, 20, 11, 10].map(room => autocompactText('967.0k', room))).toEqual(['autocompact at 967.0k', 'autocompact at 967.0k', 'auto 967.0k', 'auto 967.0k', ''])
  expect([15, 14, 8, 7].map(room => autocompactText(undefined, room))).toEqual(['autocompact off', 'auto off', 'auto off', ''])
  // [ Window ] [ Turns (3) ] [ Messages ]: 10 + 13 + 12 cells and two gaps
  expect(tabLabels(37, 3)).toEqual(['Window', 'Turns (3)', 'Messages'])
  expect(tabLabels(36, 3)).toEqual(['Window', 'Turns', 'Messages'])
  expect(tabLabels(33, 3)).toEqual(['Window', 'Turns', 'Messages'])
  expect(tabLabels(32, 3)).toEqual(['Window', 'Turns', 'Msgs'])
  expect(tabLabels(5, 3)).toEqual(['Window', 'Turns', 'Msgs'])
})

test('the pill reads as documented', () => {
  expect([pillLabel(71, false), pillLabel(71, true), pillLabel(undefined, false), pillLabel(0, false)]).toEqual(['⋐∿⋑ 71%', '⋐∽⋑ 71%', '⋐∿⋑ context', '⋐∿⋑ 0%'])
})

test('shifts list newest first; a memory file keeps its text and says where it was cut', () => {
  const at = new Date(2026, 0, 5, 9, 7).getTime()
  expect(clockTime(at)).toBe('09:07')
  const shifts = [{ at, cause: 'one', changes: 'A +1' }, { at, cause: 'two', changes: 'B +2' }]
  expect(shiftDocument(shifts)).toEqual({ title: 'shifts · newest first', sections: [{ mode: 'text', body: '09:07 two → B +2\n09:07 one → A +1' }] })
  expect(shiftDocument(shifts.slice(1)).title).toBe('shifts')
  expect(memoryDocument('/a/b/CLAUDE.MD', '# x')).toEqual({ title: '…/b/CLAUDE.MD', sections: [{ mode: 'markdown', body: '# x' }] })
  expect(memoryDocument('/a/b/rules.txt', 'x', 262_144).sections).toEqual([{ mode: 'text', body: 'x' }, { mode: 'text', body: '(cut at 256 KiB: open the file for the rest)' }])
})
