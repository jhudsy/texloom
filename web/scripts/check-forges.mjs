// Checks what the "From a git repository" dialog makes of what's typed or pasted (src/forges.ts): the
// repository's path on a connected account's server, whether an address is on that server at all, the
// server of an address not connected yet and a guess at its kind, and the branch and folder a web page is at.
import { browser, load, tally } from './lib.mjs'

browser({})
const [{ repoPath, isOn, serverOf, kindGuess, placeOf }] = await load('src/forges.ts')
const { check, report } = tally()
const eq = (name, got, want) => check(name, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got))

const man = 'https://gitlab.cs.man.ac.uk/e56834sk/maascc/-/tree/main/Master_Latex?ref_type=heads'
const gl = { kind: 'gitlab', host: 'https://gitlab.com' }
const mine = { kind: 'gitlab', host: 'https://gitlab.cs.man.ac.uk' }
const gh = { kind: 'github' }

eq('GitLab: owner/name as typed', repoPath('gitlab', gl.host, 'group/sub/name'), 'group/sub/name')
eq('GitLab: a folder page on its own server', repoPath('gitlab', mine.host, man), 'e56834sk/maascc')
eq('GitLab: a page on another server is no path here', repoPath('gitlab', gl.host, man), null)
eq('GitLab: without https://', repoPath('gitlab', gl.host, 'gitlab.com/group/name'), 'group/name')
eq('GitLab: clone addresses', [repoPath('gitlab', mine.host, 'git@gitlab.cs.man.ac.uk:e56834sk/maascc.git'), repoPath('gitlab', mine.host, 'https://gitlab.cs.man.ac.uk/e56834sk/maascc.git')], ['e56834sk/maascc', 'e56834sk/maascc'])
eq('GitHub: a page with a query', repoPath('github', 'https://github.com', 'https://github.com/owner/name/tree/main/paper?x=1'), 'owner/name')
eq('GitHub: without https://', repoPath('github', 'https://github.com', 'github.com/owner/name'), 'owner/name')

eq('on its server', [isOn(mine, man), isOn(gl, man), isOn(gh, man), isOn(gh, 'https://github.com/a/b')], [true, false, false, true])
eq('owner/name is on no server in particular', isOn(gl, 'group/name'), false)

eq('the server of an address', [serverOf(man), serverOf('git@gitlab.cs.man.ac.uk:e56834sk/maascc.git'), serverOf('ssh://git@Codeberg.org/a/b.git'), serverOf('owner/name'), serverOf('https://')],
  ['https://gitlab.cs.man.ac.uk', 'https://gitlab.cs.man.ac.uk', 'https://codeberg.org', null, null])
eq('a guess at its kind', [kindGuess(man), kindGuess('https://github.com/a/b'), kindGuess('https://codeberg.org/a/b'), kindGuess('https://git.example.org/a/b/src/branch/main'), kindGuess('https://git.example.org/a/b')],
  ['gitlab', 'github', 'gitea', 'gitea', 'gitlab'])

eq('GitLab page: branch and folder', placeOf(man), { branch: 'main', folder: 'Master_Latex' })
eq('GitLab page in a subgroup, folders down', placeOf('https://gitlab.com/g/sub/name/-/tree/dev/papers/2026%20loom'), { branch: 'dev', folder: 'papers/2026 loom' })
eq('GitHub page: branch, no folder', placeOf('https://github.com/owner/name/tree/main'), { branch: 'main', folder: '' })
eq('Gitea page', placeOf('https://codeberg.org/owner/name/src/branch/main/paper'), { branch: 'main', folder: 'paper' })
eq('no place in a repository\'s own page, owner/name or a clone address', [placeOf('https://gitlab.com/g/name'), placeOf('owner/name'), placeOf('git@gitlab.com:g/name.git'), placeOf('https://gitlab.com/tree/name')], [null, null, null, null])

report()
