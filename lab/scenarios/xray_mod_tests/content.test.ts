// What each opened row's document holds.
import { expect } from 'claude-code/testing'
import { AGENT_ROWS, AGENTS_SHOWN, agentDocument, definitionPaths } from './agent-content'
import { conversationDocument, keep, KEPT, KEPT_CHARS, sinceSeq, textOf } from './conversation-content'
import { MESSAGES_READ, messagesDocument } from './messages-content'
import { apiUserTexts, listingLine, skillDocument, skillRuns, UNRUN_LISTED, UNRUN_UNLISTED } from './skill-content'
import { cutAtEnd, stepDocument, stepRows, stepSections } from './step-content'
import { CALLS_SHOWN, rowCalls, rowTools, toolDocument, wireNames } from './tool-content'
import { layout } from './viewport-layout'
import { test } from './lab.kit'

type Any = any
const row = (role: string, text = '', more: Any = {}): Any => ({ role, text, toolUses: [], ...more })
const called = (tool: string, input: Any, text?: string, more: Any = {}) => row('assistant', '', { toolUses: [{ tool_use_id: 'x', tool, input, text, ...more }] })
const answered = (text = 'ok') => row('user', '', { toolResults: [{ tool_use_id: 'x', text }] })
const heads = (document: Any) => document.sections.map((one: Any) => one.heading)
const bodies = (document: Any) => document.sections.map((one: Any) => one.body).join('\n')

test('a step shows what was said, each call with its answer, and other context', () => {
  const sections = stepSections([row('assistant', 'I will **read**.', { toolUses: [{ tool: 'Read', input: { a: 1 }, text: 'body' }, { tool: 'Bash', input: {}, text: 'boom', isError: true }, { tool: 'Glob', input: {} }] }), answered('body'), row('user', 'a notice'), row('user', '  ')])
  expect(sections.map(one => [one.heading, one.mode])).toEqual([['response', 'markdown'], ['Read · input', 'code'], ['Read · result', 'code'], ['Bash · input', 'code'], ['Bash · error', 'code'], ['Glob · input', 'code'], ['Glob · result', 'code'], ['context', 'text']])
  expect(sections[1]!.body).toBe('{\n  "a": 1\n}')
  expect(sections[6]!.body).toBe('(no result yet)')
  expect(layout(stepDocument('t', []), 40).rows).toEqual([{ gutter: '', text: '(empty)', style: 'dim' }])
})

test('a step ends at its end row, or by count when that row is unlisted', () => {
  const rows = ['a', 'b', 'c', 'd'].map(uuid => row('user', uuid, { uuid }))
  expect(cutAtEnd(rows, 'b')?.map(one => one.uuid)).toEqual(['a', 'b'])
  expect(cutAtEnd(rows, 'z')).toBeUndefined()
  expect(stepRows(rows, rows.slice(3)).map(one => one.uuid)).toEqual(['a', 'b', 'c'])
  expect(stepRows(rows)).toHaveLength(4)
  expect(stepRows(rows.slice(3), rows)).toEqual([])
})

test('a skill\'s runs pair with their bodies in order, even two at once', () => {
  const uses = ['commit', 'other', 'commit'].map((skill, index) => ({ tool_use_id: `${index}`, tool: 'Skill', input: { skill, args: index ? '' : '-m x' }, text: `Launching ${index}` }))
  const rows = [row('assistant', '', { toolUses: [{ tool: 'Read', input: {} }, ...uses] }), answered(), row('user', 'body 0'), answered(), row('user', 'body 1'), row('user', 'body 2'), row('assistant', 'next'), row('user', 'not a body')]
  expect(skillRuns(rows, 'commit')).toEqual([{ args: '-m x', result: 'Launching 0', body: 'body 0' }, { result: 'Launching 2', body: 'body 2' }])
  const document = skillDocument('commit', rows)
  expect(document.title).toBe('commit · oldest first')
  expect(heads(document)).toEqual(['run 1 · args', 'run 1 · result', 'run 1 · body', 'run 2 · result', 'run 2 · body'])
  const unanswered = skillDocument('commit', [called('Skill', { skill: 'commit' })])
  expect(unanswered.title).toBe('commit')
  expect(bodies(unanswered)).toContain('(no result yet)')
  expect(bodies(unanswered)).toContain('no row followed the call')
})

test('an unrun skill explains its static tokens by its listing line', () => {
  const texts = ['- commit: old words', 'intro\r\n  - commit: Create a commit\r\n- commit-all: Other']
  expect(listingLine(texts, 'commit')).toBe('commit: Create a commit')
  expect(listingLine(texts, 'comm')).toBeUndefined()
  const listed = skillDocument('commit', [], texts)
  expect(listed.sections).toEqual([{ heading: 'listing', mode: 'text', body: 'commit: Create a commit' }, { mode: 'text', body: UNRUN_LISTED }])
  expect(bodies(skillDocument('commit', []))).toBe(UNRUN_UNLISTED)
  expect(bodies(skillDocument('commit', [row('user', '- commit: from rows')]))).toContain('commit: from rows')
  expect(apiUserTexts([{ role: 'user', content: [{ type: 'text', text: 'a' }, { type: 'image' }] }, { role: 'assistant', content: [{ type: 'text', text: 'b' }] }, { role: 'user', content: 'plain' as Any }])).toEqual(['a'])
})

test('a tool row lists its own calls, newest first, twenty at most', () => {
  const names = wireNames('mcp', 'claude.ai Mail', { claude_ai_Mail: 'claude.ai Mail', other: 'Other' })
  expect([...names].sort()).toEqual(['claude.ai Mail', 'claude_ai_Mail'])
  expect([...wireNames('tool', 'Bash', { x: 'Bash' })]).toEqual(['Bash'])
  const rows = [called('mcp__claude_ai_Mail__send', { to: 1 }, 'sent'), called('Bash', {}, 'x'), called('mcp__other__send', {}, 'no'), called('mcp__claude_ai_Mail__list', {}, 'two')]
  const calls = rowCalls(rows, 'mcp', names)
  expect(calls.map(one => one.text)).toEqual(['sent', 'two'])
  const tools = rowTools([{ name: 'mcp__claude_ai_Mail__send', description: 'Sends.' }, { name: 'Bash', description: 'Runs.' }] as Any, 'mcp', names)
  const document = toolDocument('claude.ai Mail', 'mcp', calls, tools)
  expect(document.title).toBe('claude.ai Mail · newest first')
  expect(heads(document)).toEqual(['call 2 · list · input', 'call 2 · list · result', 'call 1 · send · input', 'call 1 · send · result', 'about · send'])
  const many = Array.from({ length: 23 }, (_, index) => ({ tool: 'Bash', input: {}, text: `out ${index}` })) as Any
  const busy = toolDocument('Bash', 'tool', many, [{ name: 'Bash', description: 'Runs.' }] as Any)
  expect(CALLS_SHOWN).toBe(20)
  expect(heads(busy).slice(0, 2)).toEqual(['call 23 · input', 'call 23 · result'])
  expect(busy.sections).toHaveLength(42)
  expect(busy.sections[40]!.body).toBe('3 older calls not shown.')
  expect(busy.sections[41]).toMatchObject({ heading: 'about', mode: 'markdown' })
  expect(bodies(toolDocument('Bash', 'tool', [], []))).toBe('No call in the main transcript.')
  expect(toolDocument('Bash', 'tool', many.slice(0, 1), []).title).toBe('Bash')
})

const agent = (id: string, startTime: number, more: Any = {}): Any => ({ id, type: 'reviewer', status: 'running', label: `doing ${id}`, startTime, tokenCount: 42, ...more })

test('an agent row shows the newest three, each conversation newest first', () => {
  const rows = [row('user', 'Review it.'), row('assistant', 'First.'), row('assistant', 'Second.')]
  const document = agentDocument('reviewer', [{ info: agent('a', 1), rows }, { info: agent('d', 4, { name: 'dora', model: 'm1', status: 'done' }), rows: undefined }, { info: agent('b', 2), rows: [] }, { info: agent('c', 3), rows }], { path: '/r.md', text: '# R' })
  expect([AGENTS_SHOWN, AGENT_ROWS]).toEqual([3, 40])
  expect(document.title).toBe('reviewer · newest first')
  expect(heads(document).filter((one: Any) => /tokens/.test(one ?? ''))).toEqual(['dora · done · 42 tokens · m1', 'c · running · 42 tokens', 'b · running · 42 tokens'])
  const text = bodies(document)
  expect(text).toContain("Can't read its conversation.")
  expect(text.indexOf('Second.')).toBeLessThan(text.indexOf('First.'))
  expect(text).toContain('1 older agent not shown.')
  expect(document.sections.at(-1)).toEqual({ heading: 'definition · /r.md', mode: 'markdown', body: '# R' })
})

test('one agent with one entry claims no order; an ended one says so', () => {
  const title = (rows: Any[]) => agentDocument('reviewer', [{ info: agent('a', 1), rows }], undefined).title
  expect(title([called('Read', {}, 'x'), answered(), row('assistant', ' '), row('user', ' ')])).toBe('reviewer') // a call and its answer are one entry
  expect(title([row('user', 'go'), called('Read', {}, 'x')])).toBe('reviewer · newest first')
  const none = agentDocument('reviewer', [], undefined)
  expect(bodies(none)).toContain('No agent of this type listed')
  expect(bodies(none)).toContain('No definition file found')
})

test('a definition is looked for only where settings keep agents', () => {
  expect(definitionPaths('projectSettings', 'r', '/repo/', '/home')).toEqual(['/repo/.claude/agents/r.md'])
  expect(definitionPaths('userSettings', 'r', '/repo', 'C:\\Users\\me\\')).toEqual(['C:\\Users\\me/.claude/agents/r.md'])
  for (const source of ['plugin', 'built-in', undefined]) expect(definitionPaths(source, 'r', '/repo', '/home')).toEqual([])
  expect(definitionPaths('userSettings', 'r', '/repo', undefined)).toEqual([])
})

test('the transcript reads oldest first and says when it is only the last sixty', () => {
  expect(messagesDocument([])).toEqual({ title: 'transcript', sections: [{ mode: 'text', body: 'No messages yet.' }] })
  expect(messagesDocument([row('user', 'a')]).title).toBe('transcript')
  const two = messagesDocument([row('user', 'a'), row('assistant', 'b')])
  expect(two.title).toBe('transcript · oldest first')
  expect(bodies(two)).toBe('a\nb')
  expect(messagesDocument(Array.from({ length: MESSAGES_READ }, () => row('user', 'a'))).title).toBe('transcript · oldest first · last 60')
})

test('a conversation row keeps the newest twenty texts, newest first', () => {
  expect(textOf([{ type: 'text', text: 'a' }, { type: 'thinking', thinking: 'b' }, { type: 'tool_use', name: 'x' }])).toBe('a\nb')
  let list: Any[] = []
  for (let seq = 1; seq <= 23; seq += 1) list = keep(list, seq, `t${seq}`)
  expect([KEPT, list.length, list[0].seq]).toEqual([20, 20, 4])
  expect(sinceSeq(list, 21).map((one: Any) => one.text)).toEqual(['t22', 't23'])
  const document = conversationDocument('prompt', list.slice(-2))
  expect(document.title).toBe('prompt · newest first')
  expect(document.sections.slice(0, 2)).toEqual([{ heading: '2', mode: 'text', body: 't23' }, { heading: '1', mode: 'text', body: 't22' }])
  expect(document.sections[2]!.body).toContain('Messages tab')
  expect(conversationDocument('assistant text', list.slice(-1))).toMatchObject({ title: 'assistant text', sections: [{ mode: 'markdown' }, {}] })
  expect(bodies(conversationDocument('prompt', []))).toContain('Nothing kept yet')
  const [long] = keep([], 1, 'x'.repeat(KEPT_CHARS + 1)) as Any
  expect([long.text.length, long.cut]).toEqual([8_000, true])
  expect(bodies(conversationDocument('prompt', [long]))).toContain('(cut at 8000 characters)')
  expect(keep([], 1, 'x'.repeat(KEPT_CHARS))[0]?.cut).toBeUndefined()
})
