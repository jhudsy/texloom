import type { Catalog } from '../../i18n'

const zh: Catalog = {
  "The token doesn’t allow this: it needs read and write access to the repository’s contents.": "该令牌不允许此操作：它需要对仓库内容的读写权限。",
  '{{service}} said: “{{why}}”': '{{service}} 表示：“{{why}}”',
  '{{service}} refused the token for what TeXLoom does: give it the “api” scope (“read_repository” and “write_repository” work only for git itself), or, for a fine-grained token, the permissions listed where you connect it, including User: Read on its User tab.': '{{service}} 拒绝了此令牌执行 TeXLoom 所需的操作：请给它“api”范围（“read_repository”和“write_repository”只适用于 git 本身）；如果是细粒度令牌，请授予连接时列出的权限，包括其 User 标签页中的 User: Read。',
  "The repository has too many files for TeXLoom to keep in step.": "该仓库文件太多，TeXLoom 无法保持同步。",
  "That doesn’t look like a token.": "这看起来不像令牌。",
  "This browser hasn’t approved syncing the project’s repository link.": "此浏览器尚未批准同步项目关联的仓库。",
  "This project isn’t linked to a repository.": "此项目未关联任何仓库。",
}

export default zh
