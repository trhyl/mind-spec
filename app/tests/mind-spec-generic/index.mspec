# 通用性样例 · 一个仓库两个产物
#
# 用来证明类型体系不依赖移动端形状：这里没有 tab、没有底部弹层，
# 有一个 Web 前端和一个非界面服务，事件挂在能力上而不是元素上。
#
# 这份样例是构造的，不是某个真实仓库的记录；它的作用是检验模型，
# 不是给任何项目背书。

product 运营后台  #admin  kind=web  stack=typescript,react  scope=admin/src/
  page 登录  #admin.login  kind=entry  route=/login  refs=admin/src/pages/Login.tsx
  page 订单列表  #admin.orders  route=/orders  refs=admin/src/pages/Orders.tsx
  page 订单详情  #admin.order-detail  route=/orders/:id  refs=admin/src/pages/OrderDetail.tsx

product 订单服务  #api  kind=service  stack=go  scope=api/
  capability 下单接口  #api.create-order  kind=http  refs=api/internal/order/create.go
  capability 库存同步  #api.stock-sync  kind=task  refs=api/internal/stock/sync.go

constraint 金额一律用整数分  #c-money
  desc "前后端都不许用浮点数表示金额"
