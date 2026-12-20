# 入口骨架 · 样例
#
# 只放骨架：产物节点 + 界面单元与能力清单。区域与元素细节在各分片里，
# 两边用同一个 #id 衔接。
#
# 这是一份人工整理的样例，用来验证格式表达力够不够用。
# 内容取自一个真实的移动端项目，但它只是样本：格式不针对任何平台。

product hi_transfer  #hi-transfer  kind=app  stack=arkts
  page 互传页  #files  kind=tab-root  refs=feature-files/src/main/ets/FilesTab.ets
  page 设备页  #devices  kind=tab-root  refs=feature-devices/src/main/ets/DevicesTab.ets
  page 设置页  #settings  kind=tab-root  refs=feature-settings/src/main/ets/SettingsTab.ets
  page 会话详情  #conv-detail  kind=second  route=conversation-detail  refs=feature-devices/src/main/ets/pages/ConversationDetail.ets
  page 全部图片  #conv-images  kind=second  route=conversation-images  refs=feature-devices/src/main/ets/pages/ConversationImages.ets
  page 已接收文件  #received  kind=second  route=received-files  refs=feature-devices/src/main/ets/pages/ReceivedFilesPage.ets
  page 关于页  #about  kind=second  route=about  refs=feature-settings/src/main/ets/pages/AboutPage.ets
  page 政策页  #policy  kind=second  route=policy  refs=feature-settings/src/main/ets/pages/PolicyPage.ets
  capability 对端落地页  #landing  kind=web-page  refs=cap-network/src/main/ets/StaticAssets.ets
    desc "对端浏览器零安装访问；下载 / 上传 / 文本双向传输"
