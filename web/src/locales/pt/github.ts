import type { Catalog } from '../../i18n'

const pt: Catalog = {
  "The token doesn’t allow this: it needs read and write access to the repository’s contents.": "O token não o permite: precisa de acesso de leitura e escrita ao conteúdo do repositório.",
  '{{service}} said: “{{why}}”': '{{service}} disse: “{{why}}”',
  '{{service}} refused the token for what TeXLoom does: give it the “api” scope (“read_repository” and “write_repository” work only for git itself), or, for a fine-grained token, the permissions listed where you connect it, including User: Read on its User tab.': '{{service}} recusou o token para o que o TeXLoom faz: dê a ele o escopo “api” (“read_repository” e “write_repository” só servem para o próprio git) ou, para um token granular, as permissões indicadas onde você o conecta, incluindo User: Read na aba User.',
  "The repository has too many files for TeXLoom to keep in step.": "O repositório tem demasiados ficheiros para o TeXLoom o manter sincronizado.",
  "That doesn’t look like a token.": "Isso não parece um token.",
  "This browser hasn’t approved syncing the project’s repository link.": "Este navegador não aprovou sincronizar o repositório ligado ao projeto.",
  "This project isn’t linked to a repository.": "Este projeto não está ligado a nenhum repositório.",
}

export default pt
