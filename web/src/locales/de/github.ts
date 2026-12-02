import type { Catalog } from '../../i18n'

const de: Catalog = {
  "The token doesn’t allow this: it needs read and write access to the repository’s contents.": "Das Token erlaubt das nicht: Es braucht Lese- und Schreibzugriff auf den Inhalt des Repositorys.",
  '{{service}} said: “{{why}}”': '{{service}} meldet: „{{why}}“',
  '{{service}} refused the token for what TeXLoom does: give it the “api” scope (“read_repository” and “write_repository” work only for git itself), or, for a fine-grained token, the permissions listed where you connect it, including User: Read on its User tab.': '{{service}} lehnt das Token für das ab, was TeXLoom tut: Geben Sie ihm den Bereich „api“ („read_repository“ und „write_repository“ gelten nur für git selbst) oder, bei einem feingranularen Token, die Berechtigungen, die beim Verbinden genannt werden, einschließlich User: Read auf dem Tab „User“.',
  "The repository has too many files for TeXLoom to keep in step.": "Das Repository hat zu viele Dateien, als dass TeXLoom es abgleichen könnte.",
  "That doesn’t look like a token.": "Das sieht nicht nach einem Token aus.",
  "This browser hasn’t approved syncing the project’s repository link.": "Dieser Browser hat dem Abgleich mit der Repository-Verknüpfung des Projekts nicht zugestimmt.",
  "This project isn’t linked to a repository.": "Dieses Projekt ist mit keinem Repository verknüpft.",
}

export default de
