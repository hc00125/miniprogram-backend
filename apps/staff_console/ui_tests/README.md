# 客服工作台 D · 合同 v1 UI 回归

运行（项目根目录）：

```sh
node apps/staff_console/ui_tests/run.cjs
```

默认从独立副本旁的 `../evidence/kit/node_modules/jsdom` 加载 jsdom。合并到其他候选目录时显式传入隔离依赖目录：

```sh
STAFF_UI_KIT=/root/.hermes/backups/staff-console-dev-20261015-000548/streams/ui/evidence/kit \
  node apps/staff_console/ui_tests/run.cjs
```

真实模板渲染检查使用 `/usr/bin/python3.9` + 当前已安装 Django；可用 `STAFF_UI_PYTHON` 显式指定解释器。脚本只在内存配置 Django 模板引擎，不加载项目 settings、不连接数据库、不启动后端、不发送任何实际 HTTP。

## 边界

- console.test.cjs 执行**交付的真实 console.js 与 index.html DOM**，只有 HTTP transport / confirm / 上传合成文件被 mock。没有假业务后端、没有替代 controller。测试用户名、单号、密码、财务数值均是合成数据。
- template-render.test.cjs 调用真实 Django 引擎渲染交付模板，Node/DOM 检查 CSRF 字段、自动转义、导航、ID 唯一性与静态引用。
- 网络断开、HTTP 错误、请求超时、JSON 解码迟到、账号变更、撤权与原 UUID 恢复均在 transport 边界模拟；不能代替真实会话、CSRF 中间件、数据库事务或幂等/并发验收。
- CSS 断言只证明源码包含窄屏布局与表格水平滚动；不证明原生浏览器布局，更不代表 iOS/Android 真机验收。
- 生产环境没有被访问或修改。本轮没有上线授权。

## 回归原则

先冻结 endpoint/DTO 与权限名，再按身份 → 写操作 → 未知结果恢复 → 业务适配建立 RED/GREEN tracer。保留每次失败日志，不把某次 RED 错误删除伪装为全程通过。最后对交付源码做 hash，运行全部用例，再核对 hash 与改动白名单。
