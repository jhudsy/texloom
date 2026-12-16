import type { Catalog } from '../../i18n'

const zh: Catalog = {
  'Ready offline': '可离线使用',
  'Not ready offline': '尚不能离线使用',
  'Ready to work offline: every file and the latest PDF are in this browser.': '可以离线工作：所有文件和最新的 PDF 都已在此浏览器中。',
  'It has been compiled here, so compiling works offline too.': '已在此处编译过，因此离线也能编译。',
  '{{n}} files aren’t in this browser yet.': { other: '还有 {{n}} 个文件不在此浏览器中。' },
  'The TeX engine isn’t downloaded yet.': 'TeX 引擎尚未下载。',
  'It hasn’t been compiled here with the packages it uses now, so compiling offline may fail.': '尚未用它现在使用的宏包在此处编译过，因此离线编译可能失败。',
  'Click to get it ready: its files are downloaded, and it’s compiled once.': '点击进行准备：下载其文件，并编译一次。',
  'Connect to the internet to get it ready.': '请连接互联网以进行准备。',
  'This browser may clear TeXLoom’s data if the disk runs low.': '磁盘空间不足时，此浏览器可能会清除 TeXLoom 的数据。',
  'Connect to the internet to get the project ready for working offline.': '请连接互联网，为离线工作准备此项目。',
  'Getting ready…': '正在准备…',
  '{{n}} files couldn’t be downloaded: neither the server nor anyone online has them. Try again later.': { other: '有 {{n}} 个文件无法下载：服务器和在线的任何人都没有这些文件。请稍后再试。' },
  'Couldn’t get the project ready: {{error}}': '无法准备项目：{{error}}',
}

export default zh
