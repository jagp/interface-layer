// What the test kit cannot raise (a Client that fails, a person closing a pane, a
// scroll the plugin asks for itself): the plugin's own hooks, called directly with
// a small hand-made engine.
import { expect } from 'claude-code/testing'
import { register } from './register'
import { breakdown, CONTEXT, POPOUT, settle, strings, test, used } from './lab.kit'

type Any = any
const FILE = '/home/me/rules/CLAUDE.md'
const KINDS = ['Box', 'Text', 'Button', 'Link']

const handMade = (answers: Any = {}) => {
  const hooks: { name: string; when: Any; run: Any }[] = []
  const guards: Record<string, Any> = {}
  ;(register as Any)((name: string, a: Any, b?: Any) => {
    hooks.push({ name, when: b ? a : {}, run: b ?? a })
    return { catch: (pass: Any) => { guards[name] = pass } }
  }, { jumpTarget: answers.jumpTarget ?? 'os' })
  const find = (name: string, when: Any = {}) => hooks.find(one => one.name === name && Object.entries(when).every(([key, value]) => one.when[key] === value))!.run
  const store = new Map<string, { value: Any; version: number }>()
  const said = { scrolls: [] as Any[], closes: [] as string[], logs: [] as string[], toasts: [] as string[] }
  let now = 0
  const $: Any = {
    state: {
      get: async (ref: Any) => store.get(ref.key) ?? { value: undefined, version: 0 },
      set: async (ref: Any, value: Any) => { store.set(ref.key, { value, version: (store.get(ref.key)?.version ?? 0) + 1 }); return { isSet: true } },
    },
    clock: { now: async () => (now += 1_000) },
    session: { usage: async () => ({ context: { breakdown: breakdown([used('Messages', 5_000)], { memoryFiles: [{ path: FILE, tokens: 5 }] }) } }), messages: async () => [] },
    fs: { stat: async () => ({ size: 9 }), read: async () => Array.from({ length: 30 }, (_, index) => `rule ${index + 1}`).join('\n') },
    ui: {
      resolve: (e: Any) => Object.fromEntries([...KINDS, ...(['terminal', 'desktop'].includes(e.surface) ? ['Client'] : [])].map(kind => [kind, kind])),
      open: async () => ({ isPlaced: true }), panes: async () => [{ id: POPOUT, isShown: answers.isShown ?? false }],
      close: async ({ id }: Any) => { said.closes.push(id) }, invalidate: () => undefined, copy: async () => ({ isCopied: true }),
      scroll: async (to: Any) => { said.scrolls.push(to); return answers.scroll ?? {} }, toast: (text: string) => said.toasts.push(text), log: (text: string) => said.logs.push(text),
    },
    ...answers.engine,
  }
  Object.assign($.ui, answers.ui)
  const draw = async (surface = 'terminal', requestId = CONTEXT) => find('ui.render', { requestId })($, { surface, requestId, props: { bodyColumns: 80, scroll: { offset: 0 } } })
  const nodes = (tree: Any): Any[] => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === 'object' ? [tree, ...nodes(tree.children)] : []
  const all = async (surface = 'terminal') => nodes(await draw(surface))
  const post = (element: string, data: Any) => find('ui.message')($, { element, data, surface: 'terminal' }, async () => ({ passed: true }))
  const openFile = async () => {
    await find('command.run', { command: 'xrm' })($)
    await settle()
    await draw()
    for (const press of ['memory', `memory/${FILE}`]) { await post('lines/table/0', { type: 'press', press }); await draw() }
  }
  return { $, guards, find, draw, all, post, openFile, said, nodes }
}
const clientKeys = (nodes: Any[]) => nodes.filter(one => one.type === 'Client').map(one => one.key ?? one.props.key)

test('a page moves the window to its top, and back moves it to the viewport it came from', async () => {
  const lab = handMade()
  await lab.openFile()
  await lab.post('item', { type: 'popout' })
  expect(lab.said.closes).toEqual([POPOUT])
  expect(lab.said.scrolls).toEqual([{ in: CONTEXT, to: 'start' }])
  const back = (await lab.all()).find(one => one.type === 'Button' && one.props.label === 'back')
  await back.onPress()
  expect(lab.said.scrolls.at(-1)).toEqual({ in: CONTEXT, to: { key: 'item' } })
  expect(clientKeys(await lab.all())).toContain('item')
  expect(lab.said.logs).toEqual([])
})

for (const [name, scroll] of [['refused', async () => ({ deny: 'not drawn yet' })], ['failing', async () => { throw new Error('not drawn yet') }]] as const) {
  test(`a ${name} scroll back is logged, and back still works`, async () => {
    const lab = handMade({ ui: { scroll } })
    await lab.openFile()
    await lab.post('item', { type: 'popout' })
    await (await lab.all()).find(one => one.type === 'Button' && one.props.label === 'back').onPress()
    expect(lab.said.logs.join(' ')).toContain('not drawn yet')
    expect(clientKeys(await lab.all())).toContain('item')
  })
}

test('when the panes cannot be listed, a pop-out is left where it opened', async () => {
  const lab = handMade({ ui: { panes: async () => { throw new Error('no list') } } })
  await lab.openFile()
  await lab.post('item', { type: 'popout' })
  expect(lab.said.closes).toEqual([])
  expect((await lab.all()).some(one => one.props?.label === 'back')).toBe(false)
})

const REGISTERED = '    (Default)    REG_SZ    "C:\\Windows\\System32\\wscript.exe" "C:\\h\\.claude\\claudectl.vbs" "%1"\r\n'
for (const [name, jumpTarget, isInteractive, answer, commands] of [
  ['with a handler there, only looks', 'claudectl', true, 'present', ['reg']],
  ['with none, registers the plugin\'s own', 'claudectl', true, 'absent', ['reg', 'reg', 'powershell.exe', 'reg', 'reg']],
  ['in a -p run, asks nothing', 'claudectl', false, 'absent', []],
  ['with jumpTarget os, asks nothing', 'os', true, 'absent', []],
] as const) {
  test(`a Windows session start ${name}`, async () => {
    const ran: string[][] = []
    const lab = handMade({ jumpTarget, engine: {
      plugin: { root: 'C:\\plugins\\xray-mod' }, command: { register: async () => ({}) },
      process: { run: async (argv: string[]) => (ran.push([...argv]), { exitCode: argv[2]?.startsWith('HKCR') && answer === 'absent' ? 1 : 0, stdout: argv[2]?.startsWith('HKCR') && answer === 'present' ? REGISTERED : '', stderr: '' }) },
    } })
    lab.$.fs.exists = async () => true
    expect(await lab.find('session.start')(lab.$, { isInteractive }, async () => 'started')).toBe('started')
    await settle()
    expect(ran.map(argv => argv[0])).toEqual([...commands])
    if (commands.length > 1) expect(ran[2]!.at(-1)).toContain("& 'C:\\plugins\\xray-mod\\claudectl\\claudectl-register.ps1'")
  })
}

test('a slow or broken registry never holds up a session', async () => {
  const lab = handMade({ jumpTarget: 'claudectl', engine: { plugin: { root: 'C:\\p' }, command: { register: async () => ({}) }, process: { run: () => new Promise(() => undefined) } } })
  expect(await lab.find('session.start')(lab.$, { isInteractive: true }, async () => 'started')).toBe('started')
  lab.$.process.run = async () => { throw new Error('refused') }
  expect(await lab.find('session.start')(lab.$, { isInteractive: true }, async () => 'started')).toBe('started')
  await settle()
  expect(lab.said.logs.join(' ')).toContain('refused')
})

const step = async (lab: Any, index: number, more: Any = {}) => {
  const stream = lab.find('turn.step')(lab.$, { turnId: 't1', index, ...more }, async function* () { return { toolUses: [], usage: null } })
  while (!(await stream.next()).done);
  await settle()
}
const row = (text: string) => ({ door: 'prompt', origin: { kind: 'person' }, message: { type: 'user', content: [{ type: 'text', text }] } })

test('a shift is named by the main tools that ran since the last count', async () => {
  const lab = handMade()
  let tokens = 1_000
  lab.$.session.usage = async () => ({ context: { breakdown: breakdown([used('Messages', (tokens += 1_000))]) } })
  await lab.find('command.run', { command: 'xrm' })(lab.$)
  await settle()
  await step(lab, 0)
  const call = (e: Any) => lab.find('tool.call')(lab.$, e, async () => 'ran')
  expect(await call({ tool: 'Read', file_path: '/a/plan.md' })).toBe('ran')
  await call({ tool: 'Skill', skill: 'commit' })
  await call({ tool: 'Bash', agentId: 'agent-1' })
  await step(lab, 1)
  await step(lab, 2)
  expect((await lab.$.state.get({ key: 'log' })).value.map((one: Any) => one.cause)).toEqual(['Read(plan.md), Skill(commit)', 'between requests'])
})

test('a row stored without an id leaves the last anchor standing', async () => {
  const lab = handMade()
  const append = (text: string, uuid?: string) => lab.find('session.append')(lab.$, row(text), async () => ({ uuid }))
  await append('one', 'row-1')
  await append('two')
  await lab.find('turn.start')(lab.$, { turnId: 't1', text: 'go' }, async () => undefined)
  await step(lab, 0)
  expect((await lab.$.state.get({ key: 'turns' })).value[0].steps[0].startUuid).toBe('row-1')
})

test('a tally kept by an older version still gives a step its own growth', async () => {
  const lab = handMade()
  await lab.$.state.set({ key: 'attribution' }, { ledger: { calls: {} }, tally: { 'tool:Bash': { source: 'tool', item: 'Bash', chars: 40_000, calls: 1, isInferred: false } } })
  await lab.find('turn.start')(lab.$, { turnId: 't1', text: 'go' }, async () => undefined)
  await step(lab, 0)
  await lab.find('session.append')(lab.$, row('x'.repeat(400)), async () => ({ uuid: 'a' }))
  await step(lab, 1)
  const [turn] = (await lab.$.state.get({ key: 'turns' })).value
  expect(turn.steps[1].tallyAtStart - turn.steps[0].tallyAtStart).toBe(400)
})

test('a window stored by an older version reads as not measured yet', async () => {
  const lab = handMade()
  await lab.$.state.set({ key: 'snapshot' }, { at: 0, rows: [] })
  expect(strings(await lab.draw())).toEqual(['Measuring…'])
})

test('a past window that cannot be stored does not cost the shift log', async () => {
  const lab = handMade()
  const { set } = lab.$.state
  lab.$.state.set = async (ref: Any, value: Any) => { if (ref.key === 'windows') throw new Error('full'); return set(ref, value) }
  let tokens = 1_000
  lab.$.session.usage = async () => ({ context: { breakdown: breakdown([used('Messages', (tokens += 1_000))]) } })
  await lab.find('turn.start')(lab.$, { turnId: 't1', text: 'go' }, async () => undefined)
  for (let index = 0; index < 2; index += 1) { await lab.find('session.measure')(lab.$, { changed: ['context'] }, async () => undefined); await settle() }
  expect((await lab.$.state.get({ key: 'log' })).value.length).toBeGreaterThan(0)
})

test('an observer that breaks hands its event on untouched', async () => {
  const lab = handMade()
  for (const name of ['session.append', 'tool.call', 'skill.prompt', 'turn.start', 'turn.complete', 'session.compact']) {
    expect([name, typeof lab.guards[name]]).toEqual([name, 'function'])
    expect(await lab.guards[name](lab.$, 'event', async (e: Any) => `next ${e}`)).toBe('next event')
  }
})

test('a page goes with its pane, a pop-out\'s document with its own', async () => {
  const lab = handMade()
  await lab.openFile()
  await lab.post('item', { type: 'popout' })
  const close = (id: string) => lab.find('ui.close')(lab.$, { id }, async () => undefined)
  const pop = async () => strings(await lab.draw('terminal', POPOUT)).join('\n')
  expect(await pop()).toContain('rule 30')
  await close('someone-elses')
  expect(await pop()).toContain('rule 30')
  await close(POPOUT)
  expect(await pop()).toContain('Nothing popped out')
  expect((await lab.all()).some(one => one.props?.label === 'back')).toBe(true)
  await close(CONTEXT)
  expect((await lab.all()).some(one => one.props?.label === 'back')).toBe(false)
})

test('a close that is refused keeps the pop-out\'s document', async () => {
  const lab = handMade({ isShown: true })
  await lab.openFile()
  await lab.post('item', { type: 'popout' })
  expect(lab.said.closes).toEqual([])
  await lab.find('ui.close')(lab.$, { id: POPOUT }, async () => { throw new Error('kept') }).catch(() => undefined)
  expect(strings(await lab.draw('terminal', POPOUT)).join('\n')).toContain('rule 30')
})

test('messages that are not the plugin\'s are passed on', async () => {
  const lab = handMade()
  expect(await lab.post('another-plugins-widget', { type: 'scroll', by: 1 })).toEqual({ passed: true })
})

test('a press left from one tab does nothing on the other', async () => {
  const lab = handMade()
  await lab.openFile()
  const isOpen = async () => (await lab.$.state.get({ key: 'expanded' })).value.memory
  await lab.find('turn.start')(lab.$, { turnId: 't1', text: 'go' }, async () => undefined)
  const tab = async (label: string) => (await lab.all()).find(one => one.type === 'Button' && String(one.props.label).startsWith(label)).onPress()
  await tab('Turns')
  await lab.draw()
  await lab.post('lines/0', { type: 'press', press: 'memory' })
  expect(await isOpen()).toBe(true)
  await lab.post('lines/0', { type: 'press', press: 'turn/t1' })
  await tab('Window')
  await lab.draw()
  await lab.post('lines/table/0', { type: 'press', press: 'turn/t1' })
  expect((await lab.$.state.get({ key: 'expanded' })).value['turn/t1']).toBe(true)
})

// A redraw reads the pane's state before it draws. The rows on screen meanwhile are
// the last draw's, and a click on one must still do what the row says.
for (const view of ['window', 'turns']) {
  test(`a click on the ${view} tab during a redraw still lands`, async () => {
    const lab = handMade()
    await lab.openFile()
    await lab.find('turn.start')(lab.$, { turnId: 't1', text: 'go' }, async () => undefined)
    const at = view === 'window' ? { block: 'lines/table/0', press: 'memory' } : { block: 'lines/0', press: 'turn/t1' }
    await lab.$.state.set({ key: 'tab' }, view)
    await lab.draw()
    const { get } = lab.$.state
    const isOpen = async () => (await get({ key: 'expanded' })).value?.[at.press] === true
    // Hold the redraw at each of its reads in turn, and click there.
    const reads: string[] = []
    lab.$.state.get = async (ref: Any) => (reads.push(ref.key), get(ref))
    await lab.draw()
    for (let stop = 0; stop < reads.length; stop += 1) {
      let seen = 0
      let resume = () => {}
      const held = new Promise<void>(done => { resume = done })
      lab.$.state.get = async (ref: Any) => { if (seen++ === stop) await held; return get(ref) }
      const drawing = lab.draw()
      await settle(50)
      // Once the new rows are being listed (an open item's own reads), the old ones are gone by design.
      const isListing = reads.slice(0, stop + 1).filter(key => key === 'viewports').length > 0
      lab.$.state.get = get
      const before = await isOpen()
      await lab.post(at.block, { type: 'press', press: at.press })
      if (!isListing) expect([reads[stop], await isOpen()]).toEqual([reads[stop], !before])
      resume()
      await drawing
      if ((await isOpen()) !== before) await lab.post(at.block, { type: 'press', press: at.press })
      await lab.draw()
    }
  })
}

test('a scroll is answered with the next slice at once', async () => {
  const lab = handMade()
  await lab.openFile()
  const { props } = await lab.post('item', { type: 'scroll', by: 5 })
  expect(props).toMatchObject({ startLine: 5, total: 30 })
})

test('a wheel tick nobody made scrolls the pane, not a viewport', async () => {
  const lab = handMade()
  await lab.openFile()
  let passed = 0
  const tick = (origin: Any, row: number) => lab.find('ui.scroll', { requestId: CONTEXT })(lab.$, { requestId: CONTEXT, origin, pointer: { row, column: 1 }, by: 1, offset: 1, contentRows: 80 }, async () => (passed += 1))
  await tick({ kind: 'plugin' }, 12)
  expect(passed).toBe(1)
})

test('when its own bookkeeping fails, turns and requests still go through', async () => {
  const broken = async () => { throw new Error('state is down') }
  const lab = handMade({ engine: { state: { get: broken, set: broken }, clock: { now: broken } } })
  const step = lab.find('turn.step')(lab.$, { turnId: 't', index: 1 }, async function* () { yield 'chunk'; return { toolUses: [], usage: null, answer: 'reply' } })
  expect((await step.next()).value).toBe('chunk')
  expect((await step.next()).value.answer).toBe('reply')
  const inner = lab.find('turn.step')(lab.$, { turnId: 't', index: 1, agentId: 'a' }, async function* () { return { answer: 'inner' } })
  expect((await inner.next()).value.answer).toBe('inner')
  expect(await lab.find('turn.start')(lab.$, { turnId: 't', text: '' }, async () => 'started')).toBe('started')
  expect(await lab.find('turn.complete')(lab.$, { turnId: 't' }, async () => 'done')).toBe('done')
  expect(await lab.find('session.measure')(lab.$, { changed: ['context'] }, async () => 'measured')).toBe('measured')
  expect(await lab.find('skill.prompt')(lab.$, { skill: 's', path: '/s' }, async () => 'words')).toBe('words')
  await settle()
})

// Last, since the plugin remembers a failed Client for as long as it is loaded.
test('a viewport that fails on one surface is drawn as plain rows there, and only there', async () => {
  const lab = handMade()
  await lab.openFile()
  const clients = (await lab.all()).filter(one => one.type === 'Client').length
  expect(clients).toBeGreaterThan(1)
  let passed = 0
  await lab.find('ui.fault')(lab.$, { module: 'x/viewport.tsx', element: 'item', surface: 'terminal', phase: 'draw' }, async () => (passed += 1))
  expect(passed).toBe(1)
  expect(lab.said.logs.join(' ')).toContain('drawing plain rows')
  const after = await lab.all()
  expect(after.filter(one => one.type === 'Client')).toHaveLength(clients - 1)
  expect(strings(after).join('\n')).toContain('│ rule 1')
  expect(after.filter(one => one.type === 'Button').map(one => one.props.label)).toEqual(expect.arrayContaining(['▼ page', 'collapse', 'open', 'copy']))
  expect((await lab.all('desktop')).filter(one => one.type === 'Client')).toHaveLength(clients)
})

test('a table that fails is drawn as Buttons that still open their groups', async () => {
  const lab = handMade()
  await lab.openFile()
  await lab.find('ui.fault')(lab.$, { module: 'x/lines.tsx', element: 'lines/table/0', surface: 'desktop', phase: 'draw' }, async () => undefined)
  const button = (await lab.all('desktop')).find(one => one.type === 'Button' && String(one.props.label).includes('Memory files'))
  expect(button).toBeDefined()
  expect(strings((await lab.all('desktop')).map(one => one.props?.label ?? '')).join('\n')).toContain('▾ Memory files')
  await button.onPress()
  expect(strings((await lab.all('desktop')).map(one => one.props?.label ?? '')).join('\n')).toContain('▸ Memory files')
})
