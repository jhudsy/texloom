import type { Catalog } from '../../i18n'

const zh: Catalog = {
  'the project isn’t on its server yet: try again once it has synced': '项目尚未上传到其服务器：同步完成后请重试',
  'its server keeps only projects made with a creation code, and short links need the project kept there. Send the full link instead: it works just as well': '其服务器只保存使用创建码创建的项目，而短链接要求项目保存在服务器上。请改为发送完整链接：效果完全相同',
  'this project has as many short links as it may': '此项目的短链接数量已达上限',
  'the project was deleted': '项目已被删除',
  'its server doesn’t make short links': '其服务器不支持短链接',
  'its server answered {{status}}': '其服务器返回了 {{status}}',
  'This short link doesn’t work: it was deleted, or isn’t typed as it was sent.': '此短链接无效：它已被删除，或输入的与发送的不一致。',
  'Couldn’t open the short link: {{why}}': '无法打开短链接：{{why}}',
}

export default zh
