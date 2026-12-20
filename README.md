<p align="center">
  <img src="doc/logo.svg" width="112" alt="思谱 mind-spec" />
</p>

<h1 align="center">思谱 · mind-spec</h1>

<p align="center">试图让人与 AI 尽量在同一份产品文档上对齐，把人重新放回产品掌控者的位置。</p>

<p align="center"><sub><strong>思</strong>，是产品结构与意图；<strong>谱</strong>，是人与 AI 共写、可追可查的谱系。</sub></p>

本项目的目标、使命与原则见 **[`doc/goal.md`](./doc/goal.md)**。

## 本地启动

只需要 Python 3，没有第三方依赖。

```bash
python3 app/serve.py /path/to/repo                                  # 文档目录默认是 <repo>/mind-spec
python3 app/serve.py /path/to/repo --spec /path/to/mind-spec         # 文档目录不在仓库里时
```

然后打开 <http://127.0.0.1:57521/>。

- 端口固定 **57521**（临时改用 `--port`）。每次启动都会先**强制关闭占用该端口的旧进程**，再启动新的，所以重复执行上面这条命令就是重启。
- 页面左上角的 logo 按钮管理本地仓库：已关联的仓库直接列出，点一下切换（页面整页刷新）；下面的加号添加并关联一个本地仓库。
- 关联只记录路径，**不会往业务仓库里写任何东西**。清单存在 `app/.cache/repos.json`（已被 `.gitignore` 忽略）。
- 添加仓库时点「选择…」可以调起 Finder 选文件夹（仅 macOS）；也可以直接填路径。

## License

本项目以 **PolyForm Noncommercial License 1.0.0** 授权（见 [`LICENSE`](./LICENSE)）：

- 个人学习、研究、实验、业余项目及非营利组织使用：**免费**，可修改、可分发；
- 任何商业用途（含企业内部使用、SaaS / 对外提供服务、集成进收费产品、客户项目交付、付费培训等）：**须另行取得作者书面商业授权**；
- 作者本人保留全部权利，不受非商业限制约束。

> 本仓库为 **source-available（源码公开）**，因限制商业使用，不属于 OSI 定义的开源软件。
> 商业授权联系：lhy011@foxmail.com
> 项目名称与 Logo 不随代码授权。
