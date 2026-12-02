import type { Catalog } from '../../i18n'

const es: Catalog = {
  "The token doesn’t allow this: it needs read and write access to the repository’s contents.": "El token no lo permite: necesita acceso de lectura y escritura al contenido del repositorio.",
  '{{service}} said: “{{why}}”': '{{service}} dice: «{{why}}»',
  '{{service}} refused the token for what TeXLoom does: give it the “api” scope (“read_repository” and “write_repository” work only for git itself), or, for a fine-grained token, the permissions listed where you connect it, including User: Read on its User tab.': '{{service}} rechazó el token para lo que hace TeXLoom: dale el ámbito «api» («read_repository» y «write_repository» solo sirven para git en sí) o, si es un token detallado, los permisos que se indican al conectarlo, incluido User: Read en su pestaña User.',
  "The repository has too many files for TeXLoom to keep in step.": "El repositorio tiene demasiados archivos para que TeXLoom lo mantenga sincronizado.",
  "That doesn’t look like a token.": "Eso no parece un token.",
  "This browser hasn’t approved syncing the project’s repository link.": "Este navegador no ha aprobado sincronizar el repositorio vinculado al proyecto.",
  "This project isn’t linked to a repository.": "Este proyecto no está vinculado a ningún repositorio.",
}

export default es
