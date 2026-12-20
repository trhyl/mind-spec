# 分片 · 运营后台的界面细节
#
# 顶格的 page 订单列表 #admin.orders 与入口里是同一个 id，这里补它的子树。

page 订单列表  #admin.orders  -> #c-money
  region 筛选栏  #admin.orders.filter  layout=row
    element 状态选择  #admin.orders.filter.status  kind=select
      event 变更  #admin.orders.filter.status.change  trigger=change  effect="重新拉取列表，保留分页位置"
  region 订单列表区  #admin.orders.list  layout=list
    element 订单卡片  #admin.orders.list.card
      desc "左图右文：缩略图、标题、金额、状态标签"
      element 退款按钮  #admin.orders.list.card.refund  kind=button
        event 点击  #admin.orders.list.card.refund.tap  trigger=click  -> #admin.orders.list.refund-confirm
    overlay 退款确认  #admin.orders.list.refund-confirm
      desc "二次确认；确认后才真正发起退款"
