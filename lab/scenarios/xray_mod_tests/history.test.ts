// Past windows: folded small, filed per turn, stepped through.
import { expect } from 'claude-code/testing'
import { captureWindow, recordWindow, scrubbed, scrubLabel, sealWindows, stepScrub, WINDOW_ITEM_CAP, windowTable } from './window-history'
import { test } from './lab.kit'

type Any = any
const meta = (turnId: string, more: Any = {}): Any => ({ turnId, at: new Date(2026, 0, 5, 16, 2).getTime(), detail: 'full', model: 'm', total: 1_000, max: 2_000, percent: 50, isSealed: false, ...more })
const item = (index: number): Any => ({ key: `skill/s${index}`, label: `s${index}`, static: 100 - index, active: 1, calls: 2, isInferred: index === 24, children: [] })
const table = (count: number): Any => ({ total: 999, scale: 0.5, nodes: [{ key: 'skill', label: 'Skills', static: 5, active: 6, calls: 7, isInferred: true, children: Array.from({ length: count }, (_, index) => item(index)) }] })
const windows = (...ids: string[]): Any[] => ids.map(id => captureWindow(table(1), meta(id)))
const fmt = String

test('a small window comes back exactly as it was', () => {
  expect(windowTable(captureWindow(table(3), meta('a')))).toEqual(table(3))
})

test('a long group folds its smallest items into one row that keeps the sums', () => {
  expect(WINDOW_ITEM_CAP).toBe(20)
  const [group] = windowTable(captureWindow(table(25), meta('a'))).nodes as Any
  expect(group.children).toHaveLength(21)
  expect(group.children[20]).toMatchObject({ key: 'skill#rest', label: '… 5 more', static: 80 + 79 + 78 + 77 + 76, active: 5, calls: 10, isInferred: true, isRest: true })
  expect(captureWindow(table(20), meta('a')).groups[0]!.rest).toBeUndefined()
})

test('twenty crowded turns stay small enough to store', () => {
  const crowded: Any = { ...table(0), nodes: ['skill', 'mcp', 'memory', 'agent', 'tool', 'injection'].map(key => ({ ...table(0).nodes[0], key, children: Array.from({ length: 300 }, (_, index) => ({ ...item(index), label: `a-fairly-long-item-name-${index}` })) })) }
  expect(JSON.stringify(Array.from({ length: 20 }, (_, index) => captureWindow(crowded, meta(`t${index}`)))).length).toBeLessThan(300_000)
})

test('a turn\'s window is replaced until sealed, and leaves with its turn', () => {
  const list = windows('a', 'b')
  const newer = captureWindow(table(1), meta('a', { total: 5 }))
  expect(recordWindow(list, newer, ['a', 'b']).map(one => [one.turnId, one.total])).toEqual([['a', 5], ['b', 1_000]])
  expect(recordWindow(list, meta('c'), ['b', 'c']).map(one => one.turnId)).toEqual(['b', 'c'])
  const sealed = sealWindows(list, ['a'])
  expect(sealed.map(one => one.isSealed)).toEqual([true, false])
  expect(recordWindow(sealed, newer, ['a', 'b'])).toBe(sealed)
  expect(sealWindows(sealed, ['a'])).toBe(sealed)
  const ids = Array.from({ length: 30 }, (_, index) => `t${index}`)
  expect(recordWindow(windows(...ids), meta('t29'), ids)).toHaveLength(20)
})

test('stepping back and forth, live at the end', () => {
  const list = windows('a', 'b', 'c')
  expect([stepScrub(list, null, 'older'), stepScrub(list, 'b', 'older'), stepScrub(list, 'a', 'older')]).toEqual(['c', 'a', 'a'])
  expect([stepScrub(list, 'a', 'newer'), stepScrub(list, 'c', 'newer'), stepScrub(list, null, 'newer')]).toEqual(['b', null, null])
  expect([stepScrub(list, 'gone', 'older'), stepScrub([], null, 'older')]).toEqual(['c', null])
  expect(scrubbed(list, 'b')?.turnId).toBe('b')
  expect([scrubbed(list, null), scrubbed(list, 'gone')]).toEqual([undefined, undefined])
})

test('the label says past, when, how it changed, and which turn', () => {
  const list = [captureWindow(table(1), meta('a')), captureWindow(table(1), meta('b', { total: 1_600 })), captureWindow(table(1), meta('d', { total: 100 }))]
  const turn = (turnId: string, prompt: string, durationMs?: number): Any => ({ turnId, prompt, steps: [], startedAt: 0, ...(durationMs === undefined ? {} : { durationMs }) })
  const turns = [turn('a', 'first', 1), turn('b', 'second'), turn('c', 'no window', 1), turn('d', '', 1)]
  expect(scrubLabel(list, turns, list[0]!, fmt)).toBe('past · 16:02 · first')
  expect(scrubLabel(list, turns, list[1]!, fmt)).toBe('past · running · 16:02 · +600 · second')
  expect(scrubLabel(list, turns, list[2]!, fmt)).toBe('past · 16:02 · (continuation)') // the turn before it has no window
  expect(scrubLabel(list, [turns[1]!, turns[3]!], list[2]!, fmt)).toContain('· -1500 ·')
  expect(scrubLabel(list, turns, list[1]!, fmt, 12)).toBe('past · runn…')
})
