import type { Catalog } from '../../i18n'

const fr: Catalog = {
  'This server needs a creation code to store a list.': 'Ce serveur demande un code de création pour conserver une liste.',
  'The creation code this list was created with has expired.': 'Le code de création utilisé pour cette liste a expiré.',
  'The server has no room for another list.': 'Le serveur n’a plus de place pour une autre liste.',
  'The server refused the list.': 'Le serveur a refusé la liste.',
  'This server keeps project lists only for people with a creation code from its owner.':
    'Ce serveur ne conserve les listes de projets que pour les personnes ayant un code de création fourni par son propriétaire.',
  'This browser or passkey can’t encrypt with a passkey (it needs the “PRF” feature).':
    'Ce navigateur ou cette clé d’accès ne permet pas de chiffrer avec une clé d’accès (il faut la fonction « PRF »).',
  'That passkey doesn’t open a list on this server.': 'Cette clé d’accès n’ouvre aucune liste sur ce serveur.',
  'The projects in this browser will be added to this list, and anyone who has its link can open them. Use it only if the link is yours.':
    'Les projets de ce navigateur seront ajoutés à cette liste, et toute personne ayant son lien pourra les ouvrir. Ne l’utilisez que si ce lien est le vôtre.',
  'Project list': 'Liste de projets',
  'Close': 'Fermer',
  'Cancel': 'Annuler',
  'Sync now': 'Synchroniser',
  'Copied': 'Copié',
  'Copy sync link': 'Copier le lien de synchronisation',
  'Passkey added. Keep the sync link as well: it still opens the list if you lose this passkey.':
    'Clé d’accès ajoutée. Gardez aussi le lien de synchronisation : il ouvre toujours la liste si vous perdez cette clé.',
  'Add a passkey': 'Ajouter une clé d’accès',
  'Stop on this browser': 'Arrêter sur ce navigateur',
  'Sync link': 'Lien de synchronisation',
  'The passkey didn’t work. Try again.': 'La clé d’accès n’a pas fonctionné. Réessayez.',
  'There is no way to recover a lost list. The server can’t read it, so nobody can reset it for you. If you lose the sync link and every passkey, and forget any password, the list is gone for good. Your projects aren’t deleted, but you’ll need each project’s own link to open it.':
    'Une liste perdue ne peut pas être récupérée. Le serveur ne peut pas la lire, donc personne ne peut la réinitialiser pour vous. Si vous perdez le lien de synchronisation et toutes vos clés d’accès, et oubliez tout mot de passe, la liste est définitivement perdue. Vos projets ne sont pas supprimés, mais il vous faudra le lien de chaque projet pour l’ouvrir.',
  'Unlock with a passkey': 'Déverrouiller avec une clé d’accès',
  'This server doesn’t keep project lists.': 'Ce serveur ne conserve pas de listes de projets.',
  'That isn’t a sync link.': 'Ce n’est pas un lien de synchronisation.',
  'The TeXLoom app on this computer asked for your project list. Continue only if you just asked for this in the app.':
    'L’application TeXLoom de cet ordinateur a demandé votre liste de projets. Ne continuez que si vous venez de le demander dans l’application.',
  'This list was replaced or deleted. Stop on this browser, then use its new sync link.':
    'Cette liste a été remplacée ou supprimée. Arrêtez-la sur ce navigateur, puis utilisez son nouveau lien de synchronisation.',
  'That username and password are already in use. Choose another password.':
    'Ce nom d’utilisateur et ce mot de passe sont déjà utilisés. Choisissez un autre mot de passe.',
  'That username and password don’t open a list on this server.':
    'Ce nom d’utilisateur et ce mot de passe n’ouvrent aucune liste sur ce serveur.',
  'Use at least {{n}} characters.':
    'Utilisez au moins {{n}} caractères.',
  'The two passwords don’t match.':
    'Les deux mots de passe ne correspondent pas.',
  'Set a password':
    'Définir un mot de passe',
  'Unlock with a password':
    'Déverrouiller avec un mot de passe',
  'Your username and password stay on this device. Only a value worked out from them reaches the server, so it never learns either one.':
    'Votre nom d’utilisateur et votre mot de passe restent sur cet appareil. Seule une valeur calculée à partir d’eux parvient au serveur, qui ne connaît donc ni l’un ni l’autre.',
  'A forgotten password can’t be reset, by anyone. You’d need your sync link or a passkey to set a new one. Someone who got hold of the server’s data could try to guess it, so use a long password that you don’t use anywhere else.':
    'Un mot de passe oublié ne peut être réinitialisé par personne. Il vous faudrait votre lien de synchronisation ou une clé d’accès pour en définir un nouveau. Quelqu’un qui obtiendrait les données du serveur pourrait essayer de le deviner\xa0\\1 choisissez donc un mot de passe long, que vous n’utilisez nulle part ailleurs.',
  'Username or email': 'Nom d’utilisateur ou e-mail',
  'Password':
    'Mot de passe',
  'Password again':
    'Confirmer le mot de passe',
  'OK':
    'OK',
  'Passkey, added {{when}}':
    'Clé d’accès, ajoutée le {{when}}',
  'Password, set {{when}}':
    'Mot de passe, défini le {{when}}',
  'Stop this passkey opening the list? You can also delete it from your password manager.':
    'Empêcher cette clé d’accès d’ouvrir la liste\xa0\\1 Vous pouvez aussi la supprimer de votre gestionnaire de mots de passe.',
  'Remove this password?':
    'Supprimer ce mot de passe\xa0\\1',
  'Working…':
    'Calcul en cours…',
  'Password set.':
    'Mot de passe défini.',
  'Replace the sync link? The old link, and every passkey and password, will stop working. Other devices will need the new link.':
    'Remplacer le lien de synchronisation\xa0\\1 L’ancien lien, ainsi que toutes les clés d’accès et mots de passe, cesseront de fonctionner. Les autres appareils auront besoin du nouveau lien.',
  'Done. Copy the new sync link and keep it safe. Add any passkeys and password again.':
    'C’est fait. Copiez le nouveau lien de synchronisation et gardez-le en lieu sûr. Ajoutez de nouveau vos clés d’accès et votre mot de passe.',
  'Replace the sync link…':
    'Remplacer le lien de synchronisation…',
  'Delete this list from the server, for every device? Your projects aren’t deleted, and this browser keeps its own list.':
    'Supprimer cette liste du serveur, pour tous les appareils\xa0\\1 Vos projets ne sont pas supprimés, et ce navigateur conserve sa propre liste.',
  'Delete this list…':
    'Supprimer cette liste…',
  "Use this list, and your creation code, in the TeXLoom app on this computer": "Utiliser cette liste, et votre code de création, dans l’application TeXLoom de cet ordinateur",
  "Use in the TeXLoom app": "Utiliser dans l’application TeXLoom",
  "Send this browser’s list": "Envoyer la liste de ce navigateur",
  'The list needs at least one copy.': 'La liste doit avoir au moins une copie.',
  'not reached at the last sync': 'pas atteint lors de la dernière synchronisation',
  'This server needs a newer version of TeXLoom. Reload the page to get it.': 'Ce serveur a besoin d’une version plus récente de TeXLoom. Rechargez la page pour l’obtenir.',
  'Stop this passkey opening the list': 'Ne plus ouvrir la liste avec cette clé d’accès',
  'Stop this password opening the list': 'Ne plus ouvrir la liste avec ce mot de passe',
  'Nobody can recover a lost list, not even the server’s owner: keep the sync link safe.': 'Personne ne peut récupérer une liste perdue, pas même le propriétaire du serveur : gardez le lien de synchronisation en lieu sûr.',
  'None yet: only the sync link opens it.': 'Aucun pour l’instant : seul le lien de synchronisation l’ouvre.',
  'Keep an encrypted copy of the list on {{server}}': 'Conserver une copie chiffrée de la liste sur {{server}}',
  'Copies on other TeXLoom servers': 'Copies sur d’autres serveurs TeXLoom',
  'Your list is stored, encrypted, on this server. To keep it safe if this server ever goes away, you can keep copies on other TeXLoom servers too: tick one below, or type its address (such as https://texloom.example.org). Each server decides whether to take a copy; some ask for one of their creation codes. Passkeys only work on the server where they were added.': 'Votre liste est conservée, chiffrée, sur ce serveur. Pour ne pas la perdre si ce serveur disparaît un jour, vous pouvez aussi en garder des copies sur d’autres serveurs TeXLoom : cochez-en un ci-dessous, ou saisissez son adresse (par exemple https://texloom.example.org). Chaque serveur décide s’il accepte une copie ; certains demandent l’un de leurs codes de création. Les clés d’accès ne fonctionnent que sur le serveur où elles ont été ajoutées.',
  'Keep a copy of the list on that server too': 'Conserver aussi une copie de la liste sur ce serveur-là',
  'Copy the link, to paste into another browser or a password manager': 'Copier le lien, pour le coller dans un autre navigateur ou un gestionnaire de mots de passe',
  'Sync link copied.': 'Lien de synchronisation copié.',
  'Couldn’t copy: your browser didn’t allow it.': 'Copie impossible : votre navigateur ne l’a pas autorisée.',
  'Your list is synced, encrypted.': 'Votre liste est synchronisée, chiffrée.',
  'Send and fetch changes to the list now. It also happens by itself.': 'Envoyer et récupérer maintenant les modifications de la liste. Cela se fait aussi tout seul.',
  'Other ways to open it': 'Autres façons de l’ouvrir',
  'Open the list with Touch ID, Windows Hello, your phone or a security key, on this server': 'Ouvrir la liste avec Touch ID, Windows Hello, votre téléphone ou une clé de sécurité, sur ce serveur',
  'Open the list with a username and password of your choice. Nobody can reset it if you forget it.': 'Ouvrir la liste avec un nom d’utilisateur et un mot de passe de votre choix. Personne ne peut le réinitialiser si vous l’oubliez.',
  'More options': 'Plus d’options',
  'Stop or start over': 'Arrêter ou recommencer',
  'This browser keeps its projects but stops syncing the list. Other devices carry on.': 'Ce navigateur garde ses projets mais ne synchronise plus la liste. Les autres appareils continuent.',
  'If the link has got out: a new link, and the old one stops working everywhere': 'Si le lien a fuité : un nouveau lien, et l’ancien cesse de fonctionner partout',
  'Delete the list from the server for every device. Projects aren’t deleted.': 'Supprimer la liste du serveur pour tous les appareils. Les projets ne sont pas supprimés.',
  'Paste a sync link': 'Collez un lien de synchronisation',
  'Touch ID, Windows Hello, your phone or a security key. Works on this server only.': 'Touch ID, Windows Hello, votre téléphone ou une clé de sécurité. Ne fonctionne que sur ce serveur.',
  'A username and password of your choice. Nobody can reset it if you forget it.': 'Un nom d’utilisateur et un mot de passe de votre choix. Personne ne peut le réinitialiser si vous l’oubliez.',
  'With a passkey': 'Avec une clé d’accès',
  'Syncing. Now copy the sync link and keep it safe: it’s your way back in if you lose this passkey.': 'Synchronisation en cours. Copiez maintenant le lien de synchronisation et gardez-le en lieu sûr : il vous permet de revenir si vous perdez cette clé d’accès.',
  'With a password': 'Avec un mot de passe',
  'Syncing. Now copy the sync link and keep it safe: it’s your way back in if you forget this password.': 'Synchronisation en cours. Copiez maintenant le lien de synchronisation et gardez-le en lieu sûr : il vous permet de revenir si vous oubliez ce mot de passe.',
  'With the link only': 'Avec le lien seulement',
  'Paste the sync link into each browser where you want the list.': 'Collez le lien de synchronisation dans chaque navigateur où vous voulez la liste.',
  'Syncing. Now copy the sync link and keep it safe.': 'Synchronisation en cours. Copiez maintenant le lien de synchronisation et gardez-le en lieu sûr.',
  'Open the same list here with:': 'Ouvrir ici la même liste avec :',
  'Passkey': 'Clé d’accès',
  'The username and password you set for the list': 'Le nom d’utilisateur et le mot de passe que vous avez choisis pour la liste',
  'Open the list this sync link belongs to': 'Ouvrir la liste à laquelle appartient ce lien de synchronisation',
  'That password is too easy to guess. Make it longer and less predictable, or use a suggested passphrase.':
    'Ce mot de passe est trop facile à deviner. Allongez-le et rendez-le moins prévisible, ou utilisez une phrase de passe suggérée.',
  'Keep this passphrase in your password manager, or write it down somewhere safe.':
    'Gardez cette phrase de passe dans votre gestionnaire de mots de passe, ou notez-la en lieu sûr.',
  'Fill in a random passphrase that is hard to guess':
    'Remplir avec une phrase de passe aléatoire, difficile à deviner',
  'Suggest a passphrase':
    'Suggérer une phrase de passe',
  'Replace the sync link':
    'Remplacer le lien de synchronisation',
  'Whoever had the old link could also read the Zotero, GitHub, GitLab, Gitea and Dropbox tokens on the list: revoke them on those sites and connect again.':
    'Quiconque avait l’ancien lien pouvait aussi lire les jetons Zotero, GitHub, GitLab, Gitea et Dropbox de la liste : révoquez-les sur ces sites et reconnectez-vous.',
  'The new list is kept on {{server}}. Keep it on these servers too? Tick only servers you added yourself.':
    'La nouvelle liste est conservée sur {{server}}. La garder aussi sur ces serveurs ? Ne cochez que des serveurs que vous avez ajoutés vous-même.',
  'Another device, or someone else who has the sync link, added this server. Tick it only if you know it.':
    'Un autre appareil, ou quelqu’un d’autre qui a le lien de synchronisation, a ajouté ce serveur. Ne le cochez que si vous le connaissez.',
  'added elsewhere: not used here until you tick it':
    'ajouté ailleurs : pas utilisé ici tant que vous ne le cochez pas',
  'Use this project list?':
    'Utiliser cette liste de projets ?',
  'This sync link came from a link you opened, not from this browser. If you use it, every project in this browser, your creation codes, your name and your Zotero, GitHub, GitLab, Gitea and Dropbox connections (with their access tokens) go on that list, and whoever made the link can read them all. Use it only if it is your own sync link.':
    'Ce lien de synchronisation vient d’un lien que vous avez ouvert, pas de ce navigateur. Si vous l’utilisez, tous les projets de ce navigateur, vos codes de création, votre nom et vos connexions Zotero, GitHub, GitLab, Gitea et Dropbox (avec leurs jetons d’accès) vont sur cette liste, et la personne qui a créé le lien peut tout lire. Ne l’utilisez que si c’est votre propre lien de synchronisation.',
  'This browser uses a different list now: this one would take its place.':
    'Ce navigateur utilise actuellement une autre liste : celle-ci la remplacerait.',
  'Its server: {{server}}':
    'Son serveur : {{server}}',
  'Use this list':
    'Utiliser cette liste',
  'Add this browser’s projects and accounts to the list this link opens':
    'Ajouter les projets et les comptes de ce navigateur à la liste qu’ouvre ce lien',
  'The list is open here now.':
    'La liste est maintenant ouverte ici.',
  'The list goes to the program your browser opens texloom:// links with: the TeXLoom app, if it is installed. Your browser may ask before opening it.':
    'La liste va au programme avec lequel votre navigateur ouvre les liens texloom:// : l’application TeXLoom, si elle est installée. Votre navigateur peut demander avant de l’ouvrir.',
  "Your projects on your other devices": "Vos projets sur vos autres appareils",
  "This browser’s list of {{n}} projects is on your other devices too, encrypted.": ["La liste de ce navigateur, avec {{n}} projet, est aussi sur vos autres appareils, chiffrée.", "La liste de ce navigateur, avec {{n}} projets, est aussi sur vos autres appareils, chiffrée."],
  "On another computer or browser": "Sur un autre ordinateur ou navigateur",
  "Open TeXLoom there ({{site}}), choose “Open or sync your project list…”, then “I’ve set it up elsewhere”. Open the list with a passkey or password added below, or with the sync link.": "Ouvrez TeXLoom là-bas ({{site}}), choisissez « Ouvrir ou synchroniser votre liste de projets… », puis « Déjà configuré ailleurs ». Ouvrez la liste avec une clé d’accès ou un mot de passe ajouté ci-dessous, ou avec le lien de synchronisation.",
  "Keep the sync link in a password manager: it always opens the list, and nobody can recover a lost one.": "Gardez le lien de synchronisation dans un gestionnaire de mots de passe : il ouvre toujours la liste, et personne ne peut récupérer une liste perdue.",
  "The list syncs by itself as it changes.": "La liste se synchronise d’elle-même quand elle change.",
  "Use your projects on your other devices": "Utiliser vos projets sur vos autres appareils",
  "‹ Back": "‹ Retour",
  "Keep this browser’s list of projects on all your computers and browsers: a project you open or make on one is listed on the others. The list is encrypted: the server can’t read it.": "Gardez la liste de projets de ce navigateur sur tous vos ordinateurs et navigateurs : un projet que vous ouvrez ou créez sur l’un apparaît dans la liste des autres. La liste est chiffrée : le serveur ne peut pas la lire.",
  "Set it up": "Le configurer",
  "The first of your devices to use it: start with this browser.": "Le premier de vos appareils à l’utiliser : commencez par ce navigateur.",
  "I’ve set it up elsewhere": "Déjà configuré ailleurs",
  "Open the list you already use on another computer or browser.": "Ouvrir la liste que vous utilisez déjà sur un autre ordinateur ou navigateur.",
  "How will you open the list on your other devices?": "Comment ouvrirez-vous la liste sur vos autres appareils ?",
  "You also get a sync link, which always works.": "Vous obtenez aussi un lien de synchronisation, qui fonctionne toujours.",
  "That username and password are already in use. If the list is yours, go back and choose “I’ve set it up elsewhere”.": "Ce nom d’utilisateur et ce mot de passe sont déjà utilisés. Si la liste est à vous, revenez en arrière et choisissez « Déjà configuré ailleurs ».",
  "Or its sync link:": "Ou son lien de synchronisation :",
}

export default fr
