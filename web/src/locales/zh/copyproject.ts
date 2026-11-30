import type { Catalog } from '../../i18n'

const zh: Catalog = {
  'Copy of {{name}}': '{{name}} 的副本',
  'Name of the copy': '副本名称',
  'Cancel': '取消',
  'Make a copy': '创建副本',
  'The copy is a new project of your own, with its own links. It starts with the current files and settings, without the history, comments or collaborators, and it counts towards your storage.': '副本是一个属于你的新项目，有自己的链接。它包含当前的文件和设置，不包含历史记录、评论和协作者，并计入你的存储空间。',
  'Name': '名称',
  'Copying…': '正在复制…',
  'its files aren’t available right now. If it has no server copy, someone who has it needs to be online.': '其文件目前不可用。如果它在服务器上没有副本，需要拥有该项目的人在线。',
  'Copying… ({{done}} of {{total}})': '正在复制…（{{done}}/{{total}}）',
  'Couldn’t copy the project: {{err}}': '无法复制项目：{{err}}',
  'The copy is missing {{n}} files whose content isn’t available right now: {{files}}': { other: '副本缺少 {{n}} 个目前无法获取内容的文件：{{files}}' },
  "Opening the template…": "正在打开模板…",
  "Couldn’t open the template: {{err}}": "无法打开模板：{{err}}",
  "This template’s files aren’t available right now. If it has no server copy, someone who has it needs to be online.": "此模板的文件目前不可用。如果它在服务器上没有副本，需要有拥有它的人在线。",
  "You’ll get your own copy of “{{name}}” to edit and share. Your changes stay in your copy: the template itself isn’t changed, and later updates to the template won’t reach your copy.": "你将得到一份属于自己的“{{name}}”副本，可以编辑和分享。你的修改只留在你的副本中：模板本身不会改变，模板以后的更新也不会影响你的副本。",
  "Like any project, your copy is saved on the server, encrypted, and uses some of your storage.": "与任何项目一样，你的副本会加密保存在服务器上，并占用你的一部分存储空间。",
  "Name of your project": "你的项目名称",
}

export default zh
