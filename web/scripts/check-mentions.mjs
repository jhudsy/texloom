// Checks @mentions of you under past names (issue 60): renaming yourself keeps the old name as one a
// mention of you may use (src/myname.ts); renaming back takes it off; the list from another browser
// (as the project list carries it) replaces this one's; in a project, the name the owner gave your
// personal link counts too, and a past name a collaborator's personal link has now doesn't
// (src/mention.ts); the @ picker offers whoever is in the project now too. And when a comment last mentioned you (src/mentionscan.ts), for the start page.
import { browser, load, tally } from './lib.mjs'

const store = new Map()
browser({ localStorage: {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => { store.set(k, String(v)) },
  removeItem: (k) => { store.delete(k) },
}, window: { dispatchEvent() {} }, Event: class {} })
const [{ myName, pastNames, myNames }, { namesOfMe, mentionsMe, collaborators }, { mentionedAt }] = await load('src/myname.ts', 'src/mention.ts', 'src/mentionscan.ts')
const { check, report } = tally()

check('no name: none to be mentioned by', myNames().length === 0, JSON.stringify(myNames()))
myName.set('Sam')
check('a first name leaves no past one', pastNames.get().length === 0, JSON.stringify(pastNames.get()))
myName.set('Samuel')
myName.set('Sam Smith')
check('renaming keeps the names before, newest first', JSON.stringify(myNames()) === '["Sam Smith","Samuel","Sam"]', JSON.stringify(myNames()))
myName.set('sam')
check('renaming back to one (any case) takes it off', JSON.stringify(myNames()) === '["sam","Sam Smith","Samuel"]', JSON.stringify(myNames()))
myName.set('sam ')
check('the same name again changes nothing', JSON.stringify(myNames()) === '["sam ","Sam Smith","Samuel"]', JSON.stringify(myNames()))
pastNames.setText(JSON.stringify(['Other', 'Old']), Date.now() + 1)
check('the list as another browser sent it', JSON.stringify(pastNames.get()) === '["Other","Old"]' && pastNames.at() > 0, JSON.stringify(pastNames.get()))
pastNames.setText('not json', 1)
check('a damaged one is none', pastNames.get().length === 0)

const members = new Map([['me', { name: 'Dr Smith' }], ['them', { name: 'Samuel' }]])
const r = { members, keys: { memberPub: 'me' } }
const names = namesOfMe(r, 'Sam Smith', ['Samuel', 'Sam'])
check('in a project: your name, your link’s, your past ones, but not one a collaborator has now',
  JSON.stringify(names) === '["Sam Smith","Dr Smith","Sam"]', JSON.stringify(names))
check('not a personal link: no link name', JSON.stringify(namesOfMe({ members, keys: { memberPub: null } }, 'Sam Smith', [])) === '["Sam Smith"]')

const item = (text, at, replies = []) => ({ text, at, replies: replies.map(([t, a]) => ({ text: t, at: a, by: 'x' })) })
check('a mention of a past name is of you', mentionsMe(item('ask @Sam about it', 1), names))
check('one of the collaborator’s is not', !mentionsMe(item('ask @Samuel about it', 1), names))
check('nor a longer name', !mentionsMe(item('ask @Samantha', 1), names))
check('when it last mentioned you: the newest reply that does', mentionedAt(item('@Sam look', 10, [['ok', 30], ['@Dr Smith too', 20]]), names) === 20)
check('none: 0', mentionedAt(item('nobody', 10, [['still nobody', 30]]), names) === 0)

const present = new Map([[1, { user: { name: 'Bruno' } }], [2, { user: { name: 'Claude (agent)', agent: true } }], [3, { user: { name: 'anon-123' } }],
  [4, { user: { name: 'Sam Smith' } }], [5, {}], [9, { user: { name: 'Me here' } }]])
const offered = collaborators({ members, awareness: { getStates: () => present }, doc: { clientID: 9 } }, [{ ...item('hi', 1, [['ok', 2]]), by: 'Alice' }], names)
check('@ offers your collaborators: personal links, commenters, whoever is here now (an agent too); not you, nor unnamed ones',
  JSON.stringify(offered) === '["Claude (agent)","Samuel","Alice","Bruno","x"]', JSON.stringify(offered))

const seen = collaborators({ members: new Map(), awareness: { getStates: () => new Map() }, doc: { clientID: 1 } }, [], names, ['Bruno Yun', 'Bruno', 'anon-7', 'Sam'])
check('and those this browser saw in the project before (Shared with), not your own names', JSON.stringify(seen) === '["Bruno Yun","Bruno"]', JSON.stringify(seen))

report()
