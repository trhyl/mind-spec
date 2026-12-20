# 分片 · 订单服务的能力细节
#
# 顶格的 capability 与入口里是同一个 id，这里补它们的触发与效果。
# 非界面能力没有 region / element，但一样可以有事件：触发源是请求或定时器。

capability 下单接口  #api.create-order  -> #c-money
  event 收到请求  #api.create-order.request  trigger="POST /orders"  effect="校验库存后创建订单，返回订单号"

capability 库存同步  #api.stock-sync
  event 定时触发  #api.stock-sync.tick  trigger="每 5 分钟"  -> #api.create-order
