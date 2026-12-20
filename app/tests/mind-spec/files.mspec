# 分片 · 一个功能模块的细节
#
# 顶格的 page 互传页 #files 与入口里是同一个 id，这里补它的子树。
# 分片按「可独立理解的最小功能单元」切，不按固定行数。

page 互传页  #files  -> #c-route
  region 顶部标题栏  #files.titlebar
    desc "标题栏交给 HDS；右上角「合并入口」由入口壳承载，只渲染与发事件"
  region 批次卡片列表  #files.batch  layout=list
    element 批次卡片  #files.batch.card
      desc "每个批次一张卡片；文件条目 = 缩略图槽位 + 文件名，文本条目同构"
      element 分享按钮  #files.batch.card.share  kind=button
        event 点击  #files.batch.card.share.tap  trigger=tap  effect="调起系统分享面板"
      event 点击  #files.batch.card.tap  trigger=tap  -> #files.batch.overlay
    element 文本条目  #files.batch.text
      desc "缩略图槽位回落为类型图标 + 内容摘要；不拉系统预览"
  overlay 批次文件列表  #files.batch.overlay  refs=feature-files/src/main/ets/FilesTab.ets
    desc "列表视图 + 文本编辑视图；行尾「⋯」菜单承载分享与删除"
