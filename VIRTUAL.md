# 虚拟工作区部署与目录验证

目标是在原生 Codex Desktop 中看到获准展示的路径，保持文字对话和历史恢复，同时禁止客户端打开真实文件。首次部署建议先用模拟目录，在测试通过后再添加实际项目清单。模型读取源码需要单独[启用仓库工具](BROKER.md)。

## 1. 准备远端测试账号

使用专用的非特权 Linux x86-64 账号。需要 [Landlock](https://docs.kernel.org/userspace-api/landlock.html) ABI 5 或更高版本、Python 3.10 或更高版本、Git 和静态链接的 Codex CLI。测试版本为 0.177.4。将 CLI 安装到 `~/.local/bin`、`/usr/local/bin` 或 `/usr/bin`。适配器和服务应使用同一版本。

在远端项目目录运行以下命令。示例使用 `/opt/protected-codex-proxy` 和 `/home/demo`，请按实际安装路径替换。

```sh
cd /opt/protected-codex-proxy
umask 077
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v
codex login status
state="$HOME/.codex-virtual"
mkdir -p "$state"
chmod 700 "$state"
```

当前启动器要求文件形式的 ChatGPT 登录。它在独立的会话目录中引用服务账号的 `auth.json`，并为子进程授予只读权限。切勿将登录文件、代理状态或会话记录放入项目目录、公共备份或共享盘。登录凭据轮换后应重新连接。仅在服务账号的可信终端更新登录。

## 2. 设置目录清单

首次运行可以跳过本节。缺少 `names.json` 时，服务只显示两个模拟文件名。需要展示真实项目时，在受信任的环境选择一个 Git 提交并导出清单。

```sh
checkout="$HOME/src/example"
rev=$(git -C "$checkout" rev-parse --verify HEAD)
.venv/bin/python names.py "$checkout" --revision "$rev" --all-tracked > "$state/names.pending"
.venv/bin/python -m json.tool "$state/names.pending" | less
```

确认文件名本身可以公开给测试者后，替换清单。清单仅在服务启动时加载，已有服务需重启对应实例。

```sh
mv "$state/names.pending" "$state/names.json"
```

| 范围 | 默认导出 | 加上 `--all-tracked` |
|---|---|---|
| 普通跟踪文件与可执行文件 | 显示名称 | 显示名称 |
| 点目录和点文件 | 跳过 | 显示名称，例如 `.github` 和 `.gitignore` |
| 子模块 | 跳过 | 显示根目录，不进入子模块 |
| 符号链接 | 跳过 | 只显示名称，不读取目标或沿链接访问 |
| Git 内部的 `.git`、未跟踪文件、其他主机目录 | 不显示 | 不显示 |

清单由 `git ls-tree` 生成。文件的未提交修改不会改变清单，未提交的新增、删除或重命名也不会改变选定版本。代理拒绝路径穿越、控制字符和不安全的名称。清单中以 `/` 结尾的路径表示目录。若要减少暴露，可在受信任的机器上删除敏感路径及其所有子项后再发布清单。

**清单与源码范围相互独立。** 隐藏一个文件名不会撤销仓库工具的读取权限，增加目录项也不会给模型新增读取权限。启用工具时，让清单与工具使用同一版本并分别审核两种权限。

## 3. 运行并检查

在第一个终端运行以下命令。

```sh
.venv/bin/python virtual.py "$HOME/.codex-virtual"
```

在第二个终端进入同一安装目录，用第一条命令验证连接、目录、权限拒绝和历史范围。第二条命令会额外发起一次真实模型请求，消耗登录账号的额度。

```sh
.venv/bin/python check_virtual.py "$HOME/.codex-virtual/front.sock"
.venv/bin/python check_virtual.py "$HOME/.codex-virtual/front.sock" --chat
```

## 4. 接入原生 Desktop

在远端测试账号的 `~/.ssh/authorized_keys` 中，为测试公钥单独添加一行。替换路径和公钥占位符，保留 `restrict` 和固定命令。管理员使用独立账号。检查该测试者没有其他方式登录主机或读取真实仓库。

```text
restrict,command="/usr/bin/python3 /opt/protected-codex-proxy/adapter.py --virtual /home/demo/.codex-virtual" ssh-ed25519 REPLACE_WITH_TEST_PUBLIC_KEY
```

在本机 `~/.ssh/config` 中添加专用别名。首次连接前，通过可信渠道核实服务器主机密钥。

```sshconfig
Host codex-proxy-demo
    HostName demo.example.invalid
    User demo
    IdentityFile ~/.ssh/codex-demo
    IdentitiesOnly yes
    ForwardAgent no
    ClearAllForwardings yes
```

在本机运行 `ssh codex-proxy-demo 'command -v codex && codex --version'`，确认版本探测成功。然后在 Desktop 的 **Settings → Connections → SSH → Add** 选择该别名。添加项目时输入 `/workspace`。选择对应目录并新建聊天。测试提问可以用「帮我设计一个全屏切换后鼠标偏移问题的回归测试」。

## 5. 排查与验收

| 现象 | 检查方法 |
|---|---|
| 文件夹选择器为空 | 输入 `/workspace`，确认清单放在服务使用的状态目录，替换后已重启。选择器可能过滤文件和隐藏目录。 |
| 可以看到文件名却打不开 | 属于预期行为。预览、正文、Git 差异、终端和任意 MCP 调用均不开放。 |
| 模型不会列目录 | 普通虚拟模式只为 Desktop 提供目录。启用仓库工具后，新建聊天并要求调用 `repo_list`。 |
| 显示登录错误 | 检查远端服务账号的 `codex login status` 和凭据文件，确认没有混用其他账号。 |
| 旧项目依然可见 | 检查客户端缓存、固定项目和其他 SSH 别名。新策略无法撤回此前已送达的数据。 |
| 聊天无法启动 | 检查 Linux 架构、Landlock 支持和 CLI 路径。启动器权限检查失败时应保持失败，避免改接原始中继。 |

每次连接启动一个通过标准输入输出通信的 App Server。不同连接仍然共用实例的账号和会话存储，历史列表最多返回 100 项。普通虚拟模式可流式显示文字。启用仓库工具后，代理按完整消息审查再显示。

Landlock 在这里主要限制文件访问和程序执行。它不能代替网络隔离、租户隔离或宿主机权限管理。不要把本服务作为多用户系统对外开放。更多风险见[威胁模型](THREAT-MODEL.md)。
