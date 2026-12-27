// A stand-in engine for the lab's own xray-mod tests. `stand` answers what the
// plugin asks of Claude Code from one plain object, `world`, which a test may
// change at any moment; the helpers below it store transcript rows, run turns
// and read what the pane drew. These files are copied beside the plugin's
// hooks, so './register' and friends are the installed plugin's own modules.
import { test as kitTest } from 'claude-code/testing'
import type { TestBody } from 'claude-code/testing'

export type Engine = Parameters<TestBody>[0]
export type On = Parameters<TestBody>[1]
type Any = any

// The kit's own test, given a minute: a busy machine must not look like a broken plugin.
export const test = (name: string, options: Any, body?: Any) =>
  (kitTest as Any)(name, { timeoutMs: 60_000, ...(body ? options : {}) }, body ?? options)

export const CONTEXT = 'xray-mod' //      the main pane's id
export const POPOUT = 'xray-mod-view' //  the pop-out's id

// Let queued counts and redraws finish: they only ever wait on answers given at once.
export const settle = async (turns = 600) => {
  for (let turn = 0; turn < turns; turn += 1) await Promise.resolve()
}

export const used = (name: string, tokens: number) => ({ name, kind: 'used', color: 'x', tokens })
// A breakdown as the engine gives it, from its categories and item lists.
export const breakdown = (categories: Any[], more: Any = {}) => {
  const total = categories.reduce((sum, one) => sum + (one.kind === 'used' ? one.tokens : 0), 0)
  return { model: 'lab-model', totalTokens: total, rawMaxTokens: 200_000, percentage: Math.round(total / 2_000), categories, mcpTools: [], memoryFiles: [], agents: [], ...more }
}

export const newWorld = () => ({
  messages: 50_000,
  extra: {} as Any, //                         item lists laid over the default breakdown
  usage: undefined as undefined | ((detail: string) => Any), // a whole breakdown (or a promise of one) per count
  counts: [] as string[], //                   the detail of every count asked for
  rows: [] as Any[], //                        what $.session.messages() lists
  afterRead: undefined as undefined | (() => void), // runs once a read is answered
  unlisted: {} as Record<string, number>, //  where rows stood that are anchors still, but listed no more
  denied: false, //                            the transcript refuses reads
  reads: [] as Any[], //                       every transcript read's arguments
  api: [] as Any[], //                         the Messages API form
  agents: [] as Any[], own: {} as Record<string, Any[]>, //  agents and their conversations
  tools: [] as Any[] | null, toolLists: 0,
  files: {} as Record<string, string>, fileReads: [] as string[], fileSize: undefined as number | undefined,
  env: {} as Record<string, string | undefined>,
  panes: undefined as Any[] | undefined, placed: { isPlaced: true } as Any,
  opens: [] as Any[], closes: [] as string[], toasts: [] as string[], logs: [] as Any[], copies: [] as string[],
  copyAnswer: { isCopied: true } as Any,
  commands: [] as string[], paneScrolls: 0,
  stepAnswer: {} as Any, //                    laid over each model request's result
  compact: undefined as undefined | ((e: Any) => Any),
})
export type World = ReturnType<typeof newWorld>

const slashed = (path: string) => path.replace(/\\/g, '/')

export const stand = ($: Engine, on: On, change: Partial<World> = {}) => {
  const world: World = Object.assign(newWorld(), change)
  const hook = on as Any
  let now = Date.UTC(2026, 0, 5, 12)
  hook('clock.now', () => ({ value: (now += 1_000) }))
  hook('command.register', (_: Any, e: Any) => (world.commands.push(e.name), { value: { command: e.name } }))
  hook('ui.open', (_: Any, e: Any) => (world.opens.push(e), { value: world.placed }))
  hook('ui.close', (_: Any, e: Any) => (world.closes.push(e.id), { value: undefined }))
  hook('ui.toast', (_: Any, e: Any) => (world.toasts.push(e.text), { value: undefined }))
  hook('ui.log', (_: Any, e: Any) => (world.logs.push(e), { value: undefined }))
  hook('ui.copy', (_: Any, e: Any) => (world.copies.push(e.text), { value: world.copyAnswer }))
  hook('ui.panes', (_: Any) => ({ value: world.panes ?? [{ id: POPOUT, isShown: true, isPlaced: true, isFocused: true, title: '' }] }))
  hook('ui.scroll', () => ((world.paneScrolls += 1), {}))
  hook('session.usage', async (_: Any, e: Any) => {
    world.counts.push(e.breakdown)
    const counted = world.usage ? await world.usage(e.breakdown) : breakdown([used('System prompt', 3_000), used('Messages', world.messages)], world.extra)
    return { value: { context: { window: 200_000, tokens: 0, percent: 0, breakdown: counted } } }
  })
  hook('session.measure', (_: Any, e: Any) => e)
  hook('session.compact', (_: Any, e: Any) => (world.compact ? world.compact(e) : { messages: e.messages }))
  hook('session.cwd', () => ({ value: '/repo' }))
  hook('session.messages', (_: Any, e: Any) => {
    world.reads.push(e)
    if (e.as === 'api') return { value: world.api }
    if (e.agentId) return { value: world.own[e.agentId] ?? { deny: 'gone' } }
    if (world.denied) return { value: { deny: 'compacted' } }
    if (e.after === undefined) return { value: world.rows.slice(-(e.last ?? 4096)) }
    const index = world.unlisted[e.after] ?? world.rows.findIndex(row => row.uuid === e.after)
    const listed = index === -1 ? { deny: 'no such row' } : world.rows.slice(index + 1)
    world.afterRead?.()
    return { value: listed }
  })
  hook('agent.list', () => ({ value: world.agents }))
  hook('tool.list', () => ((world.toolLists += 1), world.tools ? { value: world.tools } : { deny: 'no' }))
  hook('skill.prompt', (_: Any, e: Any) => ({ text: e.text }))
  const fileAt = (path: string) => Object.keys(world.files).find(name => slashed(path).endsWith(slashed(name).replace(/^\//, '')))
  hook('fs.stat', (_: Any, e: Any) => {
    const name = fileAt(e.path)
    if (name === undefined) throw new Error('ENOENT')
    return { value: { kind: 'file', size: world.fileSize ?? world.files[name]!.length, mtimeMs: 0, isLink: false } }
  })
  hook('fs.read', (_: Any, e: Any) => {
    const name = fileAt(e.path)
    world.fileReads.push(slashed(e.path))
    return name === undefined ? { deny: 'no file' } : { value: world.files[name] }
  })
  hook('env.get', (_: Any, e: Any) => ({ value: world.env[e.name] }))
  hook('turn.start', (_: Any, e: Any) => ({ turnId: e.turnId }))
  hook('turn.complete', () => ({ text: '' }))
  hook('turn.step', async function* (_: Any, e: Any) {
    return {
      turnId: e.turnId, index: e.index, answer: '', toolUses: [], stopReason: 'end_turn',
      usage: { input_tokens: 1, cache_creation_input_tokens: 0, cache_read_input_tokens: 0, output_tokens: 1, model: 'lab-model' }, ...world.stepAnswer,
    }
  })

  // --- What the session does ---
  let uuid = 0
  // Store a row through the plugin; `listed` is how the transcript reads it back.
  const store = async (fields: Any, listed?: Any) => {
    const id = `row-${(uuid += 1)}`
    if (listed) world.rows.push({ text: '', toolUses: [], ...listed, uuid: id })
    await ($.session as Any).append({ uuid: id, ...fields })
    return id
  }
  const user = (content: Any[], more: Any = {}) => ({ type: 'user', role: 'user', content, ...more })
  const model = (content: Any[]) => ({ door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content } })
  const prompt = (text: string) => store({ door: 'prompt', origin: { kind: 'person' }, message: user([{ type: 'text', text }]) }, { role: 'user', text })
  const say = (text: string) => store(model([{ type: 'text', text }]), { role: 'assistant', text })
  const attach = (name: string, text: string, more: Any = {}) =>
    store({ door: 'attachment', origin: { kind: 'engine' }, message: { type: 'attachment', role: 'user', name, content: [{ type: 'text', text }] }, ...more })
  const ask = (id: string, tool: string, input: Any = {}, answer?: string, agentId?: string) =>
    store({ ...model([{ type: 'tool_use', id, name: tool, input }]), ...(agentId ? { agentId } : {}) },
      agentId ? undefined : { role: 'assistant', toolUses: [{ tool_use_id: id, tool, input, text: answer }] })
  const answer = (id: string, tool: string, text: string, agentId?: string) =>
    store({ door: 'tool-result', origin: { kind: 'tool', tool }, message: user([{ type: 'tool_result', tool_use_id: id, content: text }]), ...(agentId ? { agentId } : {}) },
      agentId ? undefined : { role: 'user', toolResults: [{ tool_use_id: id, text }] })
  const call = async (id: string, tool: string, input: Any, text: string, agentId?: string) => {
    await ask(id, tool, input, text, agentId)
    await answer(id, tool, text, agentId)
  }
  const step = async (turnId: string, index: number, more: Any = {}) => {
    const stream = $.turn.step({ turnId, index, model: 'lab-model', messageCount: 1, ...more } as Any)
    let next = await stream.next()
    while (!next.done) next = await stream.next()
    return next.value as Any
  }
  const start = (turnId: string, text = 'go', more: Any = {}) => ($.turn as Any).start({ text, turnId, ...more })
  const measured = async (changed: string[] = ['context']) => {
    await ($.session as Any).measure({ changed })
    await settle()
  }
  const complete = async (turnId: string, durationMs = 1_000, more: Any = {}) => {
    await ($.turn as Any).complete({ turnId, answer: '', durationMs, isAborted: false, reason: 'answer', ...more })
  }
  const end = async (turnId: string, durationMs = 1_000) => {
    await complete(turnId, durationMs)
    await measured()
  }
  const compact = async (more: Any = {}) => {
    await ($.session as Any).compact({ trigger: 'manual', messages: [{ role: 'user', text: 'summary', toolUses: [] }], ...more })
    await settle()
  }
  const run = async (command: string) => {
    const done = await $.command.run({ command, args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 100 } } as Any)
    await settle()
    return String((done as Any).text ?? '')
  }
  let paneAt = 0 // the pane's own scroll, as its surface would keep it
  const mount = (surface = 'terminal', columns = 100, offset = 0, requestId = CONTEXT) => {
    paneAt = offset
    return ($.ui as Any).mount({
      plugin: 'xray-mod', surface, component: 'Pane', requestId,
      props: { title: 'Context', isFocused: true, bodyColumns: columns, placement: 'dock', scroll: { offset, bodyRows: 40 }, view: {} },
    })
  }
  // /xrm, its count done, and the pane drawn.
  const open = async (surface = 'terminal', columns = 100, offset = 0) => {
    await run('xrm')
    return mount(surface, columns, offset)
  }
  // A person's wheel tick with the pointer over row `row` of the pane's whole tree,
  // sent as the engine sends it: the pointer counts from what the pane shows, and
  // `offset` is where the tick would move the pane. Answers whether the pane itself
  // scrolled (no viewport took the tick).
  const wheel = async (row: number, by = 1, contentRows = 80, requestId = CONTEXT) => {
    const before = world.paneScrolls
    const offset = Math.max(0, paneAt + by)
    await ($.ui as Any).scroll({ component: 'Pane', requestId, offset, by, bodyRows: 40, contentRows, origin: { kind: 'person' }, pointer: { column: 10, row: row - paneAt } })
    await settle(100)
    const isPane = world.paneScrolls > before
    if (isPane) paneAt = offset
    return isPane
  }
  return { world, store, prompt, say, attach, ask, answer, call, step, start, complete, end, measured, compact, run, mount, open, wheel }
}

// --- Reading what the pane drew ---
const isLines = (found: Any) => String(found.props.module).endsWith('lines.tsx')
export const clients = async (ui: Any): Promise<Any[]> => ui.findAll({ type: 'Client' })
export const blocks = async (ui: Any): Promise<{ key: string; props: Any }[]> =>
  (await clients(ui)).filter(isLines).map(found => ({ key: found.key, props: found.props.props }))
export const lineRows = async (ui: Any): Promise<Any[]> => (await blocks(ui)).flatMap(block => block.props.rows)
export const lineTexts = async (ui: Any): Promise<string[]> => (await lineRows(ui)).map(row => row.text)
export const lineWith = async (ui: Any, part: string) => (await lineRows(ui)).find(row => row.text.includes(part))
export const texts = async (ui: Any): Promise<string[]> => (await ui.findAll({ type: 'Text' })).map((one: Any) => one.text ?? '')
export const labels = async (ui: Any): Promise<string[]> => (await ui.findAll({ type: 'Button' })).map((one: Any) => one.text ?? '')
export const links = async (ui: Any): Promise<string[]> => (await ui.findAll({ type: 'Link' })).map((one: Any) => one.props.href)
// Everything readable: pane text, buttons, table lines and viewport rows.
export const screen = async (ui: Any): Promise<string> =>
  [...(await texts(ui)), ...(await labels(ui)), ...(await lineTexts(ui)), ...(await clients(ui)).filter(one => !isLines(one)).flatMap(one => [one.props.props.title, ...one.props.props.rows.map((row: Any) => row.text)])].join('\n')
// The viewport `key`: the props its Client got, or undefined.
export const viewport = async (ui: Any, key: string): Promise<Any> => (await clients(ui)).find(one => one.key === key)?.props.props
export const body = async (ui: Any, key: string): Promise<string> => ((await viewport(ui, key))?.rows ?? []).map((row: Any) => row.text).join('\n')
export const range = async (ui: Any, key: string) => {
  const view = await viewport(ui, key)
  return view && `${view.startLine + 1}-${view.startLine + view.rows.length}/${view.total}`
}
// The Box that directly holds the Button labelled `label`.
export const holding = async (ui: Any, label: string) =>
  (await ui.findAll({ type: 'Box' })).find((box: Any) => box.children.some((child: Any) => child?.props?.label === label))
// Click the table or turn line whose press id is `id` (or its Button where nothing pans).
export const press = async (ui: Any, id: string) => {
  for (const block of ui.pointer ? await blocks(ui) : []) {
    const y = block.props.rows.findIndex((row: Any) => row.press === id)
    if (y < 0) continue
    await ui.pointer({ type: 'down', x: 0, y, button: 'left', in: block.key })
    await ui.pointer({ type: 'up', x: 0, y, button: 'left', in: block.key })
    return settle(100)
  }
  await ui.press({ key: id })
  await settle(100)
}
// The strings of a drawn tree, in order.
export const strings = (node: Any): string[] =>
  typeof node === 'string' ? [node] : Array.isArray(node) ? node.flatMap(strings) : node && typeof node === 'object' ? strings(node.children ?? []) : []
export const drawnIn = async (ui: Any, key: string) => strings(await ui.drawn({ in: key }))
