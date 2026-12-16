import type { Catalog } from '../../i18n'

const fr: Catalog = {
  'Ready offline': 'Prêt hors ligne',
  'Not ready offline': 'Pas prêt hors ligne',
  'Ready to work offline: every file and the latest PDF are in this browser.': 'Prêt pour travailler hors ligne : tous les fichiers et le PDF le plus récent sont dans ce navigateur.',
  'It has been compiled here, so compiling works offline too.': 'Il a été compilé ici, donc la compilation fonctionne aussi hors ligne.',
  '{{n}} files aren’t in this browser yet.': ['{{n}} fichier n’est pas encore dans ce navigateur.', '{{n}} fichiers ne sont pas encore dans ce navigateur.'],
  'The TeX engine isn’t downloaded yet.': 'Le moteur TeX n’est pas encore téléchargé.',
  'It hasn’t been compiled here with the packages it uses now, so compiling offline may fail.': 'Il n’a pas été compilé ici avec les paquets qu’il utilise maintenant : la compilation hors ligne pourrait échouer.',
  'Click to get it ready: its files are downloaded, and it’s compiled once.': 'Cliquez pour le préparer : ses fichiers sont téléchargés et il est compilé une fois.',
  'Connect to the internet to get it ready.': 'Connectez-vous à internet pour le préparer.',
  'This browser may clear TeXLoom’s data if the disk runs low.': 'Ce navigateur pourrait effacer les données de TeXLoom si le disque manque d’espace.',
  'Connect to the internet to get the project ready for working offline.': 'Connectez-vous à internet pour préparer le projet au travail hors ligne.',
  'Getting ready…': 'Préparation…',
  '{{n}} files couldn’t be downloaded: neither the server nor anyone online has them. Try again later.': ['{{n}} fichier n’a pas pu être téléchargé : ni le serveur ni personne en ligne ne l’a. Réessayez plus tard.', '{{n}} fichiers n’ont pas pu être téléchargés : ni le serveur ni personne en ligne ne les a. Réessayez plus tard.'],
  'Couldn’t get the project ready: {{error}}': 'Impossible de préparer le projet : {{error}}',
}

export default fr
