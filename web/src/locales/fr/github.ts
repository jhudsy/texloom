import type { Catalog } from '../../i18n'

const fr: Catalog = {
  "The token doesn’t allow this: it needs read and write access to the repository’s contents.": "Le jeton ne le permet pas : il lui faut l’accès en lecture et en écriture au contenu du dépôt.",
  '{{service}} said: “{{why}}”': '{{service}} indique : « {{why}} »',
  '{{service}} refused the token for what TeXLoom does: give it the “api” scope (“read_repository” and “write_repository” work only for git itself), or, for a fine-grained token, the permissions listed where you connect it, including User: Read on its User tab.': '{{service}} a refusé le jeton pour ce que fait TeXLoom : donnez-lui la portée « api » (« read_repository » et « write_repository » ne servent qu’à git lui-même) ou, pour un jeton à granularité fine, les autorisations indiquées là où vous le connectez, dont User : Read dans son onglet User.',
  "The repository has too many files for TeXLoom to keep in step.": "Le dépôt contient trop de fichiers pour que TeXLoom le garde synchronisé.",
  "That doesn’t look like a token.": "Cela ne ressemble pas à un jeton.",
  "This browser hasn’t approved syncing the project’s repository link.": "Ce navigateur n’a pas approuvé la synchronisation avec le dépôt lié au projet.",
  "This project isn’t linked to a repository.": "Ce projet n’est lié à aucun dépôt.",
}

export default fr
