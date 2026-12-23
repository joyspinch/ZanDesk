# ZanDesk

Zan 原生、有人值守的一对一远程协助原型。`client/DeskWindow.html` 用 HTML 和 CSS 描述原生窗口。构建时 `--embed` 将设计稿装入可执行文件，`client/Desktop.zan` 通过 `Zan.Gui.Markup.Html.LoadWith` 创建原生控件并连接事件。运行不依赖浏览器、WebView、JavaScript 或 HTTP 服务。

## 1.0.1 预览版

仅供验证。Windows 便携包解压后运行，未签名的 MSIX 仅用于检查包内容。请勿绕过系统签名要求。正式发行需要可信代码签名和发布地址。未完成真机验证的平台仍按下文的支持范围处理。

- 会话中点「展开工具」可在流畅、均衡和高清之间循环切换。只有双方完成画质协商后才显示此按钮。显示的 fps 表示最近一段时间每秒成功解码的更新数，静止桌面可能为零。
- 共享端可点「暂停共享」，暂停后停止发送画面、撤销键鼠权限、清除工具队列并取消文件传输。恢复后只允许观看。旧查看端可能继续显示暂停前的最后一帧。Windows 成功注册紧急快捷键后会显示 Ctrl+Alt+F11，冲突时请直接点「结束协助」。
- 已连接时约 2.5 秒未收到对端控制消息会暂停并撤销操作。10 秒内原加密通道恢复可继续观看。网络地址变化、主动结束、授权到期和超时断开仍需按提示处理。会话结束前两分钟提示倒计时。
- 通过「设置与诊断」查看地址格式、本机能力和最近会话所处阶段。复制摘要前可预览内容。诊断不主动探测网络，不代表服务器可用。

## 本版升级

Windows 和 Mac 两端都请换成这版客户端。常规连接需要升级同一台 `ZanDeskServer` 才能在直连失败时使用加密中继。保留原有配置和整个 `data` 目录，尤其是数据库、证书和私钥。地址和密钥不变时无需重新分发连接码。局域网直连可独立使用。

## 连接另一台设备

双方都使用 ZanDesk 客户端。Windows、受支持的 Linux 电脑和 Mac 可在首页选择「我需要帮助」或「我要帮助别人」。手机和平板目前仅支持连接其他设备。Mac 共享功能处于试验阶段，需系统授权，尚未完成真机验证。

Windows 解压 `ZanDesk-win-x64.zip` 后运行 `ZanDesk.exe`，Linux 解压 `ZanDesk-linux-x64.zip` 后运行 `./ZanDesk.sh`。请保留包内的 `config/app.json`，确认预填的配对地址属于你信任的服务。Mac 在「关于本机」查看芯片或处理器，Apple 芯片选 `ZanDesk-macos-arm64.zip`，Intel 选 `ZanDesk-macos-x64.zip`。解压后打开 `ZanDesk.app`，核对两端地址一致。客户端无需运行 `ZanDeskServer`。

1. 客户端已内置 `43.162.119.159:7000`，配对和登录同步共用此地址。两端确认服务可信后即可开始。要更换服务器，点「设置与诊断」，可把 `IPv4地址:端口` 一起粘贴到「服务地址」栏，点「完成设置」。手动填写仅在本次运行有效，桌面端可在 `config/app.json` 中覆盖内置的 `host` 和 `port`。`127.0.0.1` 仅用于同机测试，`0.0.0.0` 仅用于服务端监听。
2. **我需要帮助**　关闭敏感内容，点击「开启协助」，等待页面显示可复制的设备 ID。通过可信渠道分别告知对方 8 位设备 ID 和控制密码。随机密码默认遮盖，点「显示」可查看。固定密码无法回显。系统剪贴板和历史记录可能保留已复制的内容。
3. **我要帮助别人**　输入或分别粘贴两组数字，保留开头的零，点击「请求连接」。桌面端也可在填好设备 ID 后按回车跳到密码框，再输完密码按回车提交。双方会知道彼此的网络地址。
4. **确认共享**　在共享电脑上核实身份后点「同意查看屏幕」。这会共享整个主显示器。默认仅观看，需要操作时再点「授权键鼠操作」。共享方可随时撤销权限或结束协助。

### 同时协助多台设备

连接第一台设备后，点顶部「＋ 连接设备」继续添加。一个窗口可保留 4 个连接，等待确认的设备也占一个位置。每台设备都要单独验证和授权。请按标签上的 8 位号码核对设备，再查看「仅看」「可控」「暂停」等状态。同一号码已有连接时，请直接选择原标签。

只有当前标签接收键鼠操作。切换会清除未提交的文字、文件选择和排队的键鼠操作。已经确认的传输仍在原连接中继续。点「结束协助」或「取消连接」只断开当前设备，随后回到连接页。关闭窗口会结束全部连接。要共享本机或切换账号，请先结束所有远程连接。

Android 客户端使用软件绘制。在 Android 15 x64 模拟器上，关闭受保护的密码框后，系统截图曾持续全黑，应用仍能响应连接请求。仅凭截图无法判断设备屏幕是否正常显示。使用密码旁的「粘贴」按钮可以直接填入密码。请注意不要把密码当作剪贴板文本发给对方。

### 没有服务器时，如何在局域网连接

1. 两端都选「局域网直连」。共享端可以在首页和等待页查看、复制本机内网 IP，多网卡时可切换或刷新。点「开启协助」，保持等待页面，邀请有效期 5 分钟。此模式无需注册或运行服务器。
2. 协助端输入 8 位设备 ID和控制密码，内网 IP 留空时，通过本地 IPv4 广播匹配当前邀请。手动连接时填共享端显示的内网 IPv4，例如 `192.168.1.25`。多网卡电脑请选择双方可以互通的地址。点击「请求连接」，共享端确认后开始查看。
3. 自动发现仅匹配主动开启的邀请。局域网协议使用 UDP 47001，仅在受信任的内网允许应用通信，请勿将端口映射到公网。访客 Wi-Fi、设备隔离、VPN 和防火墙可能限制互访。广播受限时优先手动填 IP。iOS 需要本地网络授权，签名缺少广播权限时请使用手动方式。
4. 连接成功后，协助端把可用的内网地址单独保存在本机。下次从「设备列表」选择「内网重连」，客户端自动填写设备 ID 和地址，光标移到控制密码框。地址可能被重新分配，请核实对方身份，地址过期时可清空重新发现。在其他设备上同步记录后，需在那台设备上直连一次才会有本地地址。

局域网配对和传输无需公网，不会自动切到公网配对。登录状态下，账号同步和绑定心跳仍会使用配置的 HTTPS 服务。完全离线使用时可退出账号，保存在本机，之后手动导入。

### 设备列表和备注

**设备 ID 固定为 8 位数字**，按 `1234 5678` 分组显示。每次开启协助都使用首页的号码，默认仅更换随机密码。号码保存在共享端当前用户的应用数据目录中。请保留 `device-id`，换系统用户或清空应用数据可能导致编号变化。无法保存设备标识时只能使用临时号码，无法快捷授权。

从「设备列表」点「重连」可以预填号码。输入对方本次的随机密码或已约定的固定密码。成功验证后，客户端再核对完整的内部标识，同号但内部标识不符时停止重连。对方仍需主动开启协助。账号在线状态不代表已开放连接。

1. 双方更新到支持设备记录的版本。共享方同意查看后，客户端才会在加密通道中传递设备标识。首页点「设备列表」可查看最近协助过的 100 台设备。重复协助会置顶并保留备注。同号设备用额外的内部随机数字区分，并显示同号提示。设备自报的 ID 不能证明对方身份。
2. 点「管理」填写便于辨认的名字，留空保存可以清除。每条备注上限 120 个 UTF-8 字节，约 40 个汉字。移除记录需要再次确认。请勿填写密码、设备 ID或敏感资料。
3. 未登录时仅保存在本机。Windows 保存到 `%LOCALAPPDATA%\ZanDesk`，Android 保存在应用私有目录。账号同步为可选功能，无需注册即可使用远程协助和本机记录。
4. 要跨端同步，点「登录同步」，首次使用自签证书时，在「服务器」栏全选并粘贴管理员通过可信渠道提供的完整连接码，再注册或登录。验证成功后，本机会记住该地址和端口的公钥指纹。使用受信任的公共证书时只需核对 HTTPS 地址。用户名为 3–32 位英文字母、数字或下划线，忽略大小写。账号密码至少 10 个字符，最多 256 个 UTF-8 字节。请使用独立密码。其他设备连接同一账号服务并登录同一账号即可查看记录。
5. 登录后新记录自动同步。要合并原来的本机记录，点「我的账号」→「导入本机记录」。云端已有记录和备注优先，按剩余容量导入。本机原记录仍保留。打开列表时刷新，列表停留期间每 30 秒刷新，也可以点「同步」。云端修改以服务端最后收到的保存为准。登录后新产生的已协助设备 ID 在本地按服务和账号隔离暂存，最多保留最近 100 条，重登同一账号后继续同步。网络故障时会自动退避重试，也可点「同步」。若提示本地保存失败，请在退出前同步。备注修改、删除和导入仍需在线确认。

如果提示服务器返回的设备数据无效，客户端会保留上一次成功同步的列表。请稍后点「同步」重试。若提示本机记录或待同步记录格式有误，客户端会保留原文件并停止写入该文件。请先备份原文件，在恢复本机记录前避免依赖尚未保存的新记录。

### 绑定本机和查看在线状态

在自己管理的共享电脑上登录同一账号，点「我的账号」→「绑定本机」→「确认绑定到当前账号」。已有同一设备的记录会保留备注。新电脑也可主动绑定，绑定会自动在该账号下增加记录。账号内最多 100 条记录，其中最多 99 台绑定设备。删除或在「管理」中解除绑定，会停止该账号对这台设备的状态跟踪，单独解绑保留备注。不要在他人的电脑上输入自己的账号密码。

- 已绑定的客户端在运行且登录期间约每 30 秒报一次心跳，服务端超过 90 秒未收到更新会判为离线。登出成功后本次登录的在线状态失效。列表打开时会刷新，点「同步」可手动更新。未绑定或同步失败时不推断设备是否在线。在线只代表客户端最近报到，能否连接还取决于网络和对方是否同意。
- 绑定凭据按账号、服务地址和本机安装隔离，独立于协助密码。账号服务通过 HTTPS 接收绑定凭据，数据库仅保存该凭据的摘要。设备 ID 由客户端自报，绑定状态仅在所属账号内展示，不能证明硬件所有权，也不授予远程控制权限。

### 使用会话工具

- **交换文本**　双方同意查看后均可展开工具，主动发送本机剪贴板里的纯文本，每次最多 32 KiB（按 UTF-8 计算）。收到提示后选择「复制到本机」或「忽略」。送达表示文本到达对方应用，需对方主动复制才会写入系统剪贴板。请先核对本机剪贴板内容，避免误发控制密码或私人资料。系统剪贴板和历史记录由各自设备管理。
- **鼠标**　桌面默认直接点按，手机默认触控板。可在「展开工具」→「鼠标」切换。直接点按时点击画面对应位置，触控板模式下滑动移动指针。轻点单击，连点两次双击，触屏长按半秒右击。Android 可双指上下滚动。iOS 请使用「上滚」「下滚」。手机拖动时先定位起点，点「开始拖动」，移到目标再点「结束拖动」。整次拖动在确认终点后执行。
- **键盘与输入法**　获得键鼠权限后，点远端的输入框，在本机键盘打字。可打印文字按系统提交结果发送，拼音组词阶段留在本机。回车、退格、方向键等按功能键处理。若输入法或远端应用不兼容，打开「展开工具」→「键盘」，在本机输入框完成选词，点「发送文字」或在桌面按回车提交，单行最多 1000 个 UTF-8 字节。远端换行可单独点 Enter。面板还有方向键、Tab、Esc、退格、空格、Delete、Home、End、翻页及 F1–F12。Windows 和 Mac 接收 Unicode 文字，Linux X11 只能输入当前键盘布局可映射的字符。无法输入时可手动交换文本，由对方复制后粘贴。
- **电脑之间传文件**　两端都升级后，在仅观看状态打开「展开工具」→「剪贴板」。先在文件管理器复制一个本地文件，再点「粘贴文件」，也可以点「选择文件」。核对路径后点「确认发送」。对方看到文件名和大小后点「接收并另存」，选择新的文件名。接收方确认前只发送名称和大小。每次传一个 1 字节到 64 MiB 的文件，90 秒内确认。传输期间可取消，接收完毕后才将临时文件改为目标文件名。程序不覆盖已有文件，不自动打开文件。仅接收可信来源的内容。手机端目前只支持剪贴板文本。Linux 文件选择器依赖桌面门户或相应系统工具。
- **跨系统快捷键**　获得键鼠授权后，先点远端画面让它获得焦点。Mac 控制端可按 ⌘C、⌘V、⌘A、⌘X、⌘Z、⌘⇧Z、⌘S、⌘F。Windows 和 Linux 可按 Ctrl+C/V/A/X/Z/Y/S/F，还可用 Ctrl+Shift+Z 重做。远端按目标系统转换为 Ctrl 或 Command，Mac 目标用 ⌘⇧Z 重做。应用或键盘布局可能有自己的按键规则。焦点在本机文本框中时保留本机编辑操作。复制、粘贴作用于远端应用的剪贴板，跨设备传输需双方手动操作。
- **兼容与撤销**　建议两端都升级。单次键鼠权限最长 5 分钟，撤销或会话结束时清理排队输入和待收发文本。系统剪贴板保留用户已复制的内容。操作确认超时时请先核对远端状态，避免手动重复提交。

### 控制密码和单次授权

- 默认使用 6 位随机控制密码。每次取消、拒绝、结束或过期后清除本次邀请，下次开启会更新密码。等待中可点「更换随机密码」。一次邀请内验证失败后可重试，连续 5 次失败会停用该邀请。
- 需要固定密码时，在共享电脑首页点「随机密码 · 设置」，输入两遍 12–20 位数字并点「设置固定密码」。建议使用密码管理器生成随机数字，避免生日、连续数字和账号密码。忘记密码请在本机重设，或点「改用随机密码」删除本机验证值。
- 固定模式仍可点「开启协助」，核对身份后再同意查看和授权键鼠。也可由共享端主动选择「允许本次直接控制」。10 秒内再次点击确认后，5 分钟内第一位使用新版客户端且通过固定密码验证的人可以直接查看主屏并操作键鼠，不再二次确认。只在已核实对方身份且本人在场时使用。等待时可取消，连接后可撤销或结束。键鼠权限 5 分钟后自动撤销。
- 固定模式要求双方使用新版。仅共享端本地 `control.srp` 文件保存随机盐和 SRP 验证值，不能直接回显原密码。控制密码及验证文件均不参与账号同步或配对登记。请保护应用数据目录，验证值泄露后应重设密码。切勿在同步备注里填写密码。控制端每次都需输入控制密码。
- 共享端的等待窗口为 5 分钟。等待时客户端自动续租。换密码或停止时客户端发送 UDP 注销，若丢包，旧登记可能保留到租期结束。遇到号码占用时先检查是否重复运行，稍后再试。

## 部署统一服务端

使用 `ZanDeskServer-win-x64.zip` 或 `ZanDeskServer-linux-x64.zip`。每台服务器只需运行一个 `ZanDeskServer` 进程。发布包中的 `config/app.json` 在所有 IPv4 网卡监听 7000 端口。公网地址 `43.162.119.159` 已写入客户端，云主机有公网映射时也可保留服务端的 `0.0.0.0` 监听地址。客户端和服务端请分别解压到不同目录。

1. 在云安全组和系统防火墙上向需要使用的来源开放 **UDP 7000** 用于配对和加密中继。需要账号同步时再开放 **TCP 7000** 用于 HTTPS。已部署旧版时先备份配置和数据，在切换时停止旧服务，避免占用相同端口。
2. **默认无需域名。** `tlsIP` 为客户端连接的 IPv4 地址，已预填 `43.162.119.159`。若部署在其他服务器，请修改 `tlsIP` 并同步调整客户端地址。沿用旧版配置时请手动补上 `tlsIP`。不需要账号功能时可删除该字段并移除外部证书配置，仅保留 UDP 配对与中继。
3. 在解压目录运行。Windows 使用 `.\ZanDeskServer.exe`，Linux 以专用普通用户执行 `chmod 700 ZanDeskServer`、`./ZanDeskServer`。确认日志同时显示 `UDP` 与 `HTTPS`。默认模式首次启动会在本机生成专属私钥，并将连接码写入 `data/connection.txt`。请通过已核实身份的渠道将**这一行**分发给用户。每台设备首次在「登录同步」的「服务器」栏用连接码替换预填地址。能访问 HTTPS 服务的用户可自行注册。
4. 数据库自动创建在 `data/ZanDesk.db`。如曾使用独立账号服务，先停服并备份，将旧的 `accounts.db` 和相关 SQLite 日志文件按新文件名迁移到 `data` 目录，避免覆盖已有数据库。启动新版服务端时会保留原有数据并自动新增绑定表，账号在线状态需服务端和客户端同时更新。

### 证书、连接码和备份

- 连接码由 `IP:端口#公钥指纹` 组成，可在服务器本机查看。只接受来自可信管理员的连接码。客户端不会从未验证的网络连接自动获取指纹。通过账号验证后，客户端按地址和端口保存指纹，登录后继续使用同一指纹校验同步请求。使用其他服务器时请先核实地址。
- 程序在内存中自签有效期 30 天的 IP 证书，重启或剩余不足 7 天时的下一次握手会重新签发。正常续签沿用同一私钥，客户端无需更新。请保证两端系统时间准确。此证书仅供配置指纹的客户端使用，无需在系统中安装根证书。
- **不要分发 `data/tls-key.pem` 或整个 `data` 目录。** 停服后将私钥与数据库安全备份。升级请保留 `data`，使用相同的服务账号。Linux 私钥权限为 `0600`，Windows 仅允许运行账号和 SYSTEM 访问。若私钥意外丢失而连接码仍在，服务端会停止启动，请从备份恢复原私钥。确需换钥时，停服并安全移走旧私钥和连接码，保留数据库，重启后重新通过可信渠道分发新码。客户端粘贴新码时会提示二次确认，核对无误再继续。未经确认的指纹变更应停止登录。
- 仍可在程序旁放置 `fullchain.pem` 和 `privkey.pem`，二者优先于 `tlsIP`。外部证书由管理员续签，更新后重启。这种模式下请勿使用之前自签模式的连接码。证书需包含匹配的 IP 或域名 SAN。仅存在其中一个文件或密钥与证书不匹配时启动失败。旧配置无 `tlsIP` 且无外部证书时仍仅启用 UDP。
- 管理员也可在客户端 `config/app.json` 预填 `accountServer` 和 `accountPin`，分别取连接码中 `#` 两侧的值。这样可以免去首次粘贴，配置指定的指纹优先，换钥须同步更新配置。默认使用系统或 SDK 的可信证书链。固定公钥后可接受自签证书，仍校验地址、有效期和公钥。指纹为 DER SubjectPublicKeyInfo 的 SHA-256 摘要经 Base64 编码，外部证书可用以下命令获取。

```bash
openssl x509 -in fullchain.pem -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64 -A
```

- 服务要求 TLS 1.2 或更高版本。每个来源 IP 每分钟最多 12 次注册或登录、120 次普通同步请求。心跳单独计数，每分钟每个来源 IP 最多 1200 次、每个有效会话最多 6 次，最多同时执行 2 次密码哈希。通过代理部署时注意来源 IP 可能相同。
- 账号密码通过 HTTPS 提交，服务端使用 Argon2id、独立 16 字节随机盐、64 MiB 内存、3 次迭代、2 路并行，只保存盐和哈希。每次登录签发独立的 256 位随机令牌，有效期 24 小时，服务端只存 SHA-256 摘要。客户端仅在内存中保留登录状态。退出登录成功后当前令牌失效，不影响其他端。
- SQLite 文件 `data/ZanDesk.db` 包含账号、设备内部标识、备注、会话摘要、绑定凭据摘要和最近心跳时间。设备标识和备注在数据库中可读，传输使用 HTTPS。限制文件访问权限，按需启用磁盘加密。停服后备份完整数据库，妥善保护备份。不要将数据库或私钥打进发布包。账号服务不接收远程协助的控制密码、屏幕、键鼠操作、文件或剪贴板。

## 配对配置与排障

服务端依次检查工作目录和程序目录。每处优先读取源码用的 `config/server.json`，其次读取发布包中的 `config/app.json`。两处都缺失时仅监听 `127.0.0.1:8765`。已有配置出错时会退出并写入 `ZanDeskServer.error.log`。发布包内的服务端配置如下。

```json
{
  "host": "0.0.0.0",
  "port": 7000,
  "tlsIP": "43.162.119.159",
  "maxRooms": 1024,
  "requestsPerSecond": 4000,
  "inviteSeconds": 300,
  "pairSeconds": 20
}
```

`inviteSeconds` 从上一次有效登记起算。配对后按 `pairSeconds` 保留地址供重试，已直连会话不受此租期限制。双方正在中继时，按双向活动情况续租。`maxRooms` 是登记数上限，`requestsPerSecond` 限制每秒登记请求。每个等待端约每秒请求 2.5 次，应按并发量留出余量。

`host` 设为 `0.0.0.0` 时，服务端会监听所有 IPv4 网卡。若云主机只分配了内网地址，请勿把映射的公网 IP 写入 `host`。在云安全组和系统防火墙允许客户端来源的 UDP 7000 入站。可在 PowerShell 中运行 `Get-NetUDPEndpoint -LocalPort 7000` 核实地址及进程号。TCP 端口检查不能验证此服务。

- 启动后应看到 `ZanDesk UDP 0.0.0.0:7000`。若窗口消失，在解压目录中运行 `.\ZanDeskServer.exe` 查看错误，确认端口未被另一实例占用。
- 双端填写相同的服务器公网 IPv4 和端口。共享方应先开启协助，等到显示「等待对方连接」再让协助端连接。Android 可点对应字段的「粘贴」或在系统编辑框长按粘贴。
- Windows 与 Mac 互连时，若一边停在「正在尝试 UDP 直连」，另一边停在「正在验证连接」，可能是单向网络不通。请先确认已更新两端和统一服务端，等候自动中继。若出现密码验证失败计数，核对控制密码和前导零。Mac 共享端还需允许屏幕录制及辅助功能。
- 「收到的验证回复无效」表示连接端收到了回复但无法通过认证。请确认双方版本和当前密码，必要时由共享方更新密码后重新连接。排查时只需记录两边提示，不要公开设备 ID、密码或剪贴板内容。
- 「无 UDP 回复」表示登记请求未获确认。检查地址、UDP 放行和网络路径。旧版服务端在设备 ID 不存在时也不回复。新版提示「未找到邀请」时请核对两端使用的服务器和设备 ID。
- 「已配对」之后直连超时表示地址已交换，但端点之间未完成握手。同一局域网可在两端切换到「局域网直连」，避免依赖路由器 NAT 回环。

## 支持范围

| 平台 | 协助端 | 共享主屏及授权键鼠 |
| --- | --- | --- |
| Windows x64 | 支持 | GDI 主屏、当前交互桌面 |
| Linux x64 | 支持 | 仅本地 X11，需支持 24 位 TrueColor、XCB、XRandR 1.5 和 XTEST，Wayland 禁用采集 |
| macOS 11+（Apple Silicon、Intel x64） | 原生协助端，待实机验证 | 试验性主屏共享与键鼠，需屏幕录制和辅助功能权限 |
| Android | 原生触摸控制端 | 不提供共享，编译时排除 Linux X11 采集后端 |
| iOS / iPadOS 15+ ARM64 | 需开发者签名，待实机验证 | 未接入采集 |

Mac 作为共享端时，首次发起邀请按系统提示允许屏幕录制。需要授权操作时，在「系统设置 → 隐私与安全性 → 辅助功能」中允许 ZanDesk，必要时重新打开应用。未授予辅助功能时仅可观看。使用 CoreGraphics 主屏采集接口，系统版本、权限或受保护内容可能导致采集失败或黑屏。两种架构均为交叉编译，未进行 Mac 真机验证。

画面使用 JPEG，单帧最多 200,000 字节。流畅、均衡、高清的尺寸上限分别为 800×450、1280×720、1920×1080。最短采集间隔分别为 33、33、66 ms，实际帧率受采集、编码、网络和解码影响。未完成协商时沿用 1024×720、250 ms。发送端根据帧大小和线路调整间隔，积压时临时降低分辨率和频率，静止桌面在仅观看时减少采集。重复画面跳过传输，约每 2.5 秒补发整帧。文件分块发送，每批最多 17,600 字节，逐批确认，传输中断后需重新发送。客户端会话从认证完成起最长 30 分钟。断线后需重新配对。尚不支持文件夹传输、多显示器切换、音频或无人值守访问。

## 网络与安全边界

- `server/DirectoryService.zan` 在统一服务端内负责 UDP 地址登记。固定 20 字节请求含协议版本、角色和 `SHA-256("ZanDesk/2/" + 设备 ID)` 的前 16 字节。支持共享端登记或续租（1）、协助端加入（2）、原共享端注销（6）。回复等待（3）、对端 IPv4 与端口（4）、找不到邀请（5）或号码已占用（7）。注销无回复。
- `client/PeerLink.zan` 优先复用登记套接字直连，对同一 IP 下的端口变化重试。约 2 秒未完成验证时，向同一服务端请求中继。双方可互通后固定会话路线。正在直连的会话不会在掉线后自动切到中继。若网络完全禁止 UDP，常规连接和中继都可能失败。局域网模式不使用中继。
- `server/RelayRouter.zan` 默认启用，可在服务端配置增加 `"disableRelay": true` 关闭。中继仅在已配对的两个地址间转发公开握手参数及端到端密文，服务端可见端点地址、包大小和时间。两端各自使用 16 字节随机票据确认回程，双向活动窗口 12 秒，最长 30 分钟。每对每秒上限 2 MiB、2500 包，全局每秒上限 16 MiB、24000 包。中继会占用服务器带宽。
- 设备 ID 仅用于定位，控制密码用于验证连接。`client/Pairing.zan` 基于 SRP-6a 使用 RFC 5054 的 2048 位组、SHA-256 和每次连接新生成的随机参数。客户端用 HKDF 派生双向密钥，用 AES-256-GCM 认证加密会话数据包。控制消息按序号丢弃迟到或重复包，键鼠操作须匹配当次授权。`client/AssistTools.zan` 给新版输入和剪贴板分片分别设置确认与有限重试，接收端按请求编号去重。画面乱序重组，只保留最新一帧，画面分片未实现丢包重传和拥塞控制。
- 登记服务能看到摘要和网络地址，收不到控制密码。8 位设备 ID的摘要不能保证号码保密。6 位密码只适合有人值守的场景，不能替代人工核实身份和本机批准。UDP 登记报文未加密，配对服务没有服务器身份认证。HTTPS 负责账号和记录同步。协议尚未经独立安全审计，未做公网压力和多种 NAT 兼容测试。

## 本机运维

在服务端配置中加入可选的 `"monitorPort": 9701`，重启后仅在服务器本机访问 `http://127.0.0.1:9701/`。`/metrics` 输出 JSON，`/healthz` 在启用同步时还检查账号数据库。端口默认关闭，不要通过公网代理暴露。登记数包含延迟回收的过期条目，配对次数按地址匹配计，不能据此推断已授权的会话数。已有部署不会自动改变登记限额，请根据实测负载调整。

数据库维护工具需要 Python 3。以服务账号在受限且加密的目录中操作，目标必须是新文件，文件系统应支持硬链接。定期备份应由服务器的任务计划调用，并检查退出码和剩余空间。

```bash
python -I tools/database.py backup data/ZanDesk.db private/snapshot.db
python -I tools/database.py restore private/snapshot.db private/recovered.db
```

恢复副本会清除旧登录会话。请在隔离环境验证设备和备注后停服切换，保留旧库及其日志以便回退。密钥、证书和配置仍需另行安全备份。不要将数据库放入发行目录。

## 服务端离线构建

在仓库根目录运行 `python -I tools/release_server.py --out build/server-run-01`，可从当前 Git 提交单独构建 Windows 和 Linux 的 amd64 纯 Zan 服务端。`--target windows` 或 `--target linux` 可限定平台。每次使用新输出目录，未提交改动不会进入源码快照。需要 Git、Python 3.11 和与客户端共享的 Zan SDK（`ZANDESK_SDK` 快照或 `ZANC` 编译器）。

服务端发布与客户端发布共用同一套 Zan 编译器、运行库与官方包（`Zan.Data.Sqlite`、`Zan.Net`、`Zan.Security`、`Zan.Json`），以 `--publish --link-mode static -Oz --strip` 生成零外部动态库依赖的静态单文件程序。工具链或回归失败时停止，保留 `status.json` 记录发布失败阶段。运行 `python -I tests/release_server.py` 检查同机两次独立构建的哈希、失败隔离、旧产物保护及本机回环监控。

全部目标通过后生成 `packages/SHA256SUMS` 和未签名的 ZIP。每个包附带 `DEPENDENCIES.json` 及 `THIRD-PARTY-NOTICES.txt`。`compilerInputs` 来自同次编译的 `--emit-deps`，记录标准库、官方包与项目源码分组摘要；`availablePackages` 与 `noticeFiles` 记录包清单和许可声明文件的相对路径及统一换行符后的 SHA-256。仍需人工复核源文件内的单独声明、生成代码及适用许可义务。

## 客户端构建环境

Windows x64 主机使用 `zan-sdk.lock.json` 锁定本地构建输入。首次准备时将下方的 DLL 路径换成本机配套文件。默认从相邻的 `../zan-lang` 读取 Git 对象、预编译工具、MinGW 库和包目录，亦可传 `--repo` 指定位置。已有匹配快照时直接复用，不必重复准备。

```powershell
python -I tools/zan_sdk.py --llvm "C:\LLVM\bin\LLVM-C.dll" --out build/zan-0.2.22
python -I tests/release_client.py
python -I -O tests/client_compatibility.py
python -I tools/release_client.py --target apple --out build/apple-run-01
python -I tools/release_client.py --target linux --out build/linux-run-01
python -I tools/release_client.py --target android --out build/android-run-01
```

快照保存在 `build/zan-0.2.22/sdk`，其他位置可通过 `ZANDESK_SDK` 指定。运行库、加速库、标准库和 Apple 链接文件取自锁定的 Git 提交。编译器、GUI 生成器、LLVM、MinGW 与 Zan 包按实际文件哈希校验。准备和构建均要求新输出目录。升级时可使用 `--candidate` 在独立目录生成候选锁，经比对及回归后更新仓库锁。保留旧快照供回退，禁止将私有工具链装入应用包。

`tests/client_compatibility.py` 需要本地 Git 包含 `828aab8` 和当前 HEAD，以及已缓存的锁定 Zan SDK（若基线提交仍含旧版服务端则可通过 `--baseline-server` 传入预编译基线二进制或自动回退）。它分别编译两个提交的会话代码和服务端，在 `127.0.0.1` 上用合成画面和模拟输入测试局域网直连、旧中继、新中继三条线路。每条线路交换新旧共享端和查看端角色，分别验证拒绝与同意，共 12 组。中继测试关闭双向直连路径，检查双方实际线路。验证范围包括默认仅观看、单独授权、模拟点击、撤权、恢复观看和结束。新版共享端还会验证暂停期间停止采集。

请与 `build.sh test` 错开运行，两者均占用回环 UDP 47001。可追加 `--report build/compatibility.json`，全部通过后写入新文件，记录版本、测试组合和丢弃的直连包数量。已有报告不会被覆盖。移动端、实际桌面、公网线路及安装包升级另行验收。

`tools/release_client.py` 从 ZanDesk 的 HEAD 提取源码，使用临时运行库缓存，编译前后校验 SDK。`--target apple` 交叉构建两个 macOS 架构和通用 iPhone/iPad 包，`--target windows` 运行本地回归并生成未加版本资源的 Windows 客户端。`--target all` 为默认选项，依次编译 Windows、Apple、Linux 和 Android 共七个目标。查看 `status.json` 定位失败阶段。全部所选目标通过后在 `artifacts` 生成文件和 `SHA256SUMS`。正式签名和真机验收需单独进行。

`status.json` 中的 `zanWarnings` 按构建步骤统计 Zan 编译器警告编号和次数。`test-accounts` 与 `test` 是测试程序，`desktop`、`android`、`android-x64` 等是各发布目标。某一步的空对象表示该步骤未检测到带编号的 Zan 警告。该统计不包含 Java 等其他工具的提示，也不保存原始日志和本机路径。Windows 测试命令异常退出时，`failedTestPhase` 记录最后启动的子步骤。若标记缺失或顺序异常，值为 `unknown`。请结合 `step` 和 `exitCode` 定位故障。

`tools/release_client.py` 在 `test-accounts`、`test` 和 `desktop` 三个 Windows 步骤检查 K0004、S0203 和 W2216。任一编号再次出现都会停止该次构建，失败阶段和计数保存在 `status.json`。其他编号继续记录。单独运行 `bash build.sh test` 时可直接查看编译器输出。

客户端发布还需要 PATH 中的 `llvm-readobj.exe`。`platforms.lock.json` 的 `clientInventory` 记录当前使用的 LLVM 19.1.5 工具摘要、各平台直接导入的动态库、可复核的链接输入路径和库参数。工具、目标格式、导入库或链接清单不符时发布停止。变更依赖时请复核新旧差异及许可，再更新锁文件。离线合包和恢复无需 LLVM。

`DEPENDENCIES.json` 的 `availablePackages` 列出快照内全部包及其版本和许可。`buildOutputs` 按客户端产物分别记录以下信息。

- `compilerInputs` 来自同次编译的 `--emit-deps`。记录编译器载入的 Zan 包、标准库等各组文件数和相对路径清单的 SHA-256。绝对路径和原始清单仅存于临时目录。编译器及链接器可能裁剪未用代码。
- `native` 来自 `llvm-readobj --needed-libs`。它记录原生程序的格式、SHA-256 和直接导入的动态库。Mac、iOS 和 Android 检查归档内的程序或 `libmain.so`，Windows 记录加版本和签名前的原始程序，便携包另复查最终 EXE 导入表。
- `linkEvidence` 记录可复核的对象、归档、动态库和 Apple `.tbd` 接口文件的相对位置与 SHA-256。`members` 由锁定 SDK 的 `llvm-ar t` 按归档顺序列出，保留同名成员。`flags` 单列库参数。
- 新构建先按 `zan-sdk.lock.json` 核对 `ld.lld.exe` 和 `llvm-ar.exe` 的文件摘要，再检查两个工具报告的版本。两者当前均为 20.1.8，结果保存到 `status.json` 的 `nativeTools`。合包时按构建提交核对该记录。独立读取原生导入表的 `llvm-readobj` 使用单独的版本锁。
- Apple 的 `payload.appleBuild` 来自归档内可执行文件的 Mach-O 加载指令。构建、合包和离线恢复会核对目标架构、系统、最低系统版本、链接时写入的 SDK 与 LLD 版本、加载器路径，以及直接链接库的路径和版本。程序声明的最低系统版本还须与 `Info.plist` 一致。当前仅接受已复核的加载指令。新增搜索路径、弱链接或转发库时需重新复核。链接时声明的 SDK 版本不能证明已通过对应系统的安装和运行测试。
- Windows、Apple 和 Android 使用 `LLD_REPRODUCE` 在临时目录收集原始链接输入。脚本将文件名和参数规范化，对照 `lldReplay` 中的 `commandSHA256` 后，用 SDK 内的 LLD 分别带 `/verbose`、`-why_load` 和 `--trace` 重新链接。重放程序须与出包的原生程序逐字节相同，Windows 两者各自归零 COFF 时间戳后再比较。临时对象、响应文件和重放程序均不随包分发。
- `trace.resolvedLibraries` 记录按库名匹配到的唯一文件及摘要，`archiveSHA256` 和 `extractedMembers` 分别记录归档摘要及重放时提取的成员。构建和合包按目标复核 `traceSHA256`。更新 SDK、链接参数或代码导致清单变化时，需核对实际差异后再更新锁文件。
- Linux 在生成程序的同一次链接中向 GNU ld 传递两次 `--trace`。`trace.systemFiles` 记录打开的系统文件及摘要，路径以 `system/` 代替解析符号链接后的 `/usr/lib/`。`trace.extractedMembers` 记录从每份归档提取的成员，空数组表示没有提取成员。发布构建和离线合包都按平台锁复核。链接器仍可能裁剪已提取成员中的未用代码。运行时直接依赖另见 `native`。
- `payload.libraryLiterals` 从原生程序中提取具有 Zan 0.2.22 字符串标记的完整库名和系统框架路径。这些候选可能与直接导入重叠，可能来自未执行的分支，也可能漏掉动态拼接的路径。不能用它推断某个库已经加载。
- `tools/loader_sources.py` 按发布目标和架构复查 `--emit-deps` 中的加载调用。查看构建目录下 `status.json` 的 `loaderSources`。`matched` 只计入已启用条件分支里的字面量、常量和已复核缓冲区，`unmatched` 列出尚未找到来源的候选库名。`inactiveBranch` 标明未启用分支。无法判断的条件记为 `unknownBranch`，与未解析的参数一并计入 `unresolvedCount`。报告记录相对路径、行号、源码摘要及候选库名。该检查不能证明某个调用在真实设备上执行过。
- 锁定编译器的 `RuntimeLocator.CollectRuntimeSources` 为运行库 I/O 文件单独定义 `ZAN_CO_DRIVER`。复核 `winmm.dll` 时，工具只在 `rt_io_sched_worker.zan` 的相对路径和摘要均匹配时采用该定义。更新 SDK 时需重新确认编译器传入的宏及源码内容。
- Zan 为 Android 同时定义 `ANDROID` 和 `LINUX`。Linux 桌面采集使用 `LINUX && !ANDROID && !OHOS`，能力检测和采集入口使用同一条件。Android 预览构建检查两个架构 APK 中的 `libmain.so`，发现已知 X11 库名或 XCB 采集符号时停止出包。此检查只覆盖列出的标记，仍需在设备上验收控制端行为。
- Android 的 `AndroidGlue.zan` 先用 `dladdr` 获取本模块路径，再用 `dlopen` 的 `RTLD_NOW | RTLD_NOLOAD` 查找已加载的模块并通过 `dlsym` 获取 `main`。`status.json` 将该调用单列为 `selfLookup`，不计入固定库名。构建时核对 `AndroidGlue.zan` 和 `AndroidNative.zan` 均在编译输入中且摘要匹配，检查唯一启用的 `AndroidNative.Dlopen` 调用及参数。更换 SDK 时请重新核实路径来源、参数、原生声明并更新 `clientInventory.payload.androidSelfLookup`。
- `DEPENDENCIES.json` 中每个 APK 的 `androidSelfLookup` 记录源码、`libmain.so` 摘要、模块名、导入和导出符号。发布构建用锁定的 `llvm-readobj` 核对 ELF 动态符号。合包和离线恢复对照平台锁与实际原生程序摘要校验记录，无需安装 LLVM 或执行 APK。静态核验无法确定设备上实际加载的路径或入口是否执行成功。
- Windows 可以单独运行 `bash build.sh test-tabs`。离屏标签测试只查询自身进程，在窗口就绪、等待同意、观看合成画面、两台分别授权、切换标签、关窗后，逐项核查直接导入、库名字面量和运行库在缓冲区内构造的候选名称。已加载的候选须来自系统目录。结果写入 `build/test/tab-modules.json`。该测试使用 CPU 后端和模拟适配器，无法覆盖采样间隔内的短暂加载、候选集以外的模块或真实桌面采集。
- 构建 Windows 或全平台客户端时，`status.json` 的 `windowsOffscreenTabs` 记录上述观察，`windowsRuntimeSources` 单列已复查的源码与候选名。`rt_mem_slab.zan` 构造 `msvcrt.dll` 和 `ucrtbase.dll`，`rt_io_addr.zan` 将 `crypt32.dll` 转成宽字符。发布脚本核对桌面编译输入与 `platforms.lock.json` 中的文件摘要。升级 SDK 时若这些文件变化，需重新检查缓冲区内容及调用位置，同步更新 `tools/tab_modules.py` 和锁文件。
- `payload.linuxXvfbStartup` 在独立的 Linux Xvfb 窗口出现约半秒后，读取当前测试子进程的可执行文件映射，核对设备号和 inode。记录 `/usr/lib` 下的系统库摘要、Ubuntu 包版本及 `/usr/share/doc` 下版权声明的相对路径与摘要。只覆盖 CPU 后端开窗时刻，包含间接依赖，无法覆盖所有运行阶段或其他平台。
- `payload.embedded` 核对原生程序中带标记的资源名与数量。5 个应用输入来自 Git 快照和 `build.sh`，另有 Zan.Gui 的样式和图标库。`sourceSHA256` 对应编译前的源文件。Windows 和 Linux 新构建的客户端还会用 SDK 读取 19 项内嵌资源并记录 `runtimeResourceSHA256`，其他平台仍待验证运行时读取内容。`payload.icons` 记录 Windows ICO 内各幅图像及 Apple、Android 归档内图标的摘要。Linux 复用内嵌的 PNG。
- 七个目标共用 `platforms.lock.json` 中的 `clientInventory.payload.packedResources`。构建、合包和离线恢复按 Zan 0.2.22 的布局核对资源名顺序、资源区长度和 SHA-256（含对齐填充），并将 19 项源文件摘要按资源名汇总为 `inputsSHA256`。更改版本、配置、窗口、图标、皮肤或 SDK 后，请核查构建报错中的候选摘要与输入差异，再更新锁并复测两个桌面端的读取结果。此检查只覆盖原生文件中的打包字节，Apple 和 Android 的运行时读取仍需真机验证。
- 新构建的 `payload.archiveFilesSHA256` 记录 Apple 的 `Info.plist`、IPA 的 `PkgInfo` 和 Android 的 `AndroidManifest.xml`、`classes.dex`、`resources.arsc`。构建和离线合包会核对完整文件列表、这些文件的内容摘要及 Apple 文件权限。更改版本号、权限声明、Android 编辑器或打包模板时需复核文件差异并更新 `platforms.lock.json`。合包旧快照时仍使用对应提交的校验规则。
- 这些检查使用 `platforms.lock.json` 的 `clientInventory.payload`。客户端构建和合包使用 Python 3.11.9、zlib 1.3.1，生成移动图标使用 Pillow 12.1.0。更新依赖或图标时需复核各目标的输入与产物，再同步锁文件。仅按可信摘要恢复完整包时无需安装这些特定版本。
- `THIRD-PARTY-NOTICES.txt` 随清单提供 SDK 和包许可，`additionalNotices` 索引快照内检测到的额外许可及声明文件。`licenseReview` 为 `pending` 的资源仍需核实来源和授权，包括 `icons/tabler.json`。还需单独核实源文件内的声明、链接组件及各平台实际分发义务。

新矩阵在合包时按构建提交中的平台锁复核链接清单，并与 `client/status.json` 中的 `inventorySHA256` 比对。摘要用于发现清单变化。正式发布还需签名和独立可信的校验来源。旧提交沿用当时的清单要求。

`--target linux` 要求项目和输出目录可通过 WSL 的 `Ubuntu` 发行版访问。使用 Ubuntu 24.04 x64、Python 3、g++-13、binutils、Xvfb、xauth 和 x11-utils。`platforms.lock.json` 记录链接工具和开发库版本，可用 `wsl -d Ubuntu --exec python3 -I tools/linux_client.py versions` 比对。脚本使用快照中的源码预编译运行库，核对参与链接的文件摘要，在 Ubuntu 上动态链接和精简二进制，再使用临时用户目录、回环地址和独立虚拟屏幕检查窗口启动。`artifacts/ZanDesk` 是未压缩的 Linux 程序，复制到 Linux 后需保留可执行权限。

用 `wsl -d Ubuntu --exec /usr/bin/python3 -I tools/linux_client.py verify-tools` 单独复核 `clientInventory.linkEvidence.linux.tools`。构建在链接前和隔离开窗后各核验一遍。检查范围包括 GCC 驱动及其选择的链接器、`collect2`、LTO 辅助文件、`strip`、`readelf`、Python、`dpkg-query`、Xvfb 及开窗检查工具。`files` 保存相对 `/usr` 的实际路径与 SHA-256，`owners` 和 `packages` 记录 Ubuntu 软件包归属与安装版本，`versions` 记录工具版本输出与 GCC 目标架构。工具选择记录无法证明所有辅助文件都在本次链接中执行过。

工具或软件包升级后，先复核实际文件、版本和路径变化，再更新平台锁并重跑构建。客户端 `DEPENDENCIES.json` 的 `buildOutputs.ZanDesk.linkEvidence.tools` 随包保存。合包与离线恢复复核记录和平台锁的一致性，不调用本机 Linux 工具。早期预览继续使用各自提交中的核验范围。

使用 `wsl -d Ubuntu --exec python3 -I tools/linux_client.py review-notices build/linux-review-01` 在本地生成复核材料。每次指定一个新目录。工具对照当前平台锁，重新核对 Linux 链接输入、启动映射、Ubuntu 软件包归属和版权声明，记录链接器实际提取的系统归档成员。`notices/index.json` 关联文件、软件包版本和声明摘要，`notices/<SHA256>.txt` 保存去重的原文，含声明中直接指向 `/usr/share/common-licenses/` 的许可文本。某份声明引用的全部许可未必都适用于当前程序。材料不随预览分发，仍需人工确认实际分发义务。

`--target android` 使用 Android Platform 35 修订版 2、Build Tools 36.1.0、Pillow 12.1.0 和 `JAVA_HOME` 下的 Eclipse Adoptium JDK 25.0.1+8-LTS（Windows x64）。通过 `ANDROID_HOME` 或 `ANDROID_SDK_ROOT` 指定 SDK，另需相邻 `../zan-lang` 仓库中的锁定提交，可用 `ZANDESK_ZAN_REPO` 指定其他路径。脚本按 `platforms.lock.json` 校验 SDK、JDK 关键文件和版本元数据，核对锁定提交中两个架构的链接库和应用壳。构建结束再次检查工具链，在 `status.json` 的 `androidInputs` 保存项目输入摘要。离线合包按构建提交重新比对这些记录，早期预览继续使用当时的规则。

最终 APK 检查包括原生入口、资源、合并的 DEX、版本、权限、禁用备份和明文流量设置、v2 签名。每次构建只在临时目录生成一把调试密钥，两个架构共用，结束时随目录清理。不同构建之间无法依靠该临时签名覆盖升级。

运行 `python -I tools/android_notices.py <含 status.json 的构建目录> <新建的复核目录>`，从包含 `androidInputs` 的 `android` 或 `all` 构建中提取本地复核材料。`notices/index.json` 分别列出 Android SDK 工具声明、原生源码的版权头、两架构链接输入和归档成员。按摘要保存声明原文，不复制 SDK 程序或完整源码。复核目录独立于预览包，`licenseReview` 保持 `pending`，分发前还需人工核实各组件的来源和许可义务。

## 跨平台离线预览和恢复

在同一 Git 提交上依次构建，以下目录名每轮更换。合包脚本检查客户端七个目标和服务端两个目标的成功记录、提交号、文件清单、校验和、平台及依赖信息。配置、版本和说明来自构建时的提交。请保留完整构建目录，散放的二进制文件无法提供所需的来源记录。

```powershell
python -I tools/release_server.py --out build/matrix/run-01/server
python -I tools/release_client.py --target all --out build/matrix/run-01/client
python -I tools/package_release.py build/matrix/run-01 --out build/offline/run-01
```

成功后从 `build/offline/run-01/packages` 取得 `ZanDesk-full.zip` 和分平台包。`RELEASE.json` 包含构建提交和原始输入的 SHA-256，`SHA256SUMS` 覆盖包内文件。完整 ZIP 的 SHA-256 另存于 `ZanDesk-full.zip.sha256`。请将验收通过的摘要独立保存在可信记录中。这些校验可发现文件损坏与误混版本，无法替代发布者签名。Windows 便携版使用矩阵构建的原始程序，带版本资源的 Windows ZIP 和 MSIX 由下节单独生成。

需要取回先前验收的预览包时，请用对应的独立记录替换示例摘要。恢复只读入新版格式的完整 ZIP，在新目录中重建分平台包，无需 Git 和 SDK。恢复时会复核九个内层包的文件列表、目标架构、桌面端与服务端配置、文件权限和 Linux 启动脚本。带相应清单的包还会复核桌面资源读取记录、Apple 和 Android 归档内的程序、图标与配置文件摘要。恢复过程不会执行包内程序、安装软件、替换当前版本或变更数据库。合包及恢复均拒绝覆盖已有输出目录。若失败，可检查本次目录的 `status.json`。

带 `clientInventory` 的预览包在恢复时重新计算七个原生程序的 SHA-256，对照 `DEPENDENCIES.json` 与随包平台锁核对目标、读取工具、直接导入库清单、编译输入分组和包名。带 `linkEvidence` 的版本还会检查链接输入、库参数和已有的跟踪记录。LLD 显式链接的静态库摘要须与重放记录一致，提取的同名成员数量不能超过归档内的记录数。离线恢复只核对随包信息，不会重新编译源码或重放链接。

```powershell
python -I tools/package_release.py build/offline/run-01/packages/ZanDesk-full.zip --restore-sha256 '已记录的64位摘要' --out build/offline/restore-01
```

运行 `python -I -O tests/package_release.py` 验证合包与恢复。将 `ZANDESK_TEST_ROLLBACK` 设为 `1`（并传入已核验的 `--baseline` 旧版服务端二进制）后运行 `python -I tests/release_server.py` 或直接运行 `python -I tests/server_rollback.py 新程序路径 [--baseline 基线程序路径]`，可在临时数据库和回环端口上验证跨版本升级读取、备份副本启动以及恢复时清除会话。生产切换仍需独立验证配置、备份和升级期间新增数据的处理方案。

## Windows 发布

在已提交的干净工作区，按前文准备 Zan SDK 快照，安装 Git for Windows、Python 3.11、Pillow 和 Windows SDK。运行 `pwsh -NoProfile -File tools/release_windows.ps1` 可生成带版本号和提交号的预览包，输出在 `build/windows`。脚本使用上述纯 Zan 离线构建生成服务端和依赖清单，运行数据库、账号和会话回归，检查可执行文件版本、压缩包内容、MSIX 及校验清单。相同版本和提交重复构建时输出到独立目录。开发时直接运行 `build.sh` 仍使用 `ZANC`，不执行快照校验。

可先运行 `python -I tools/package_msix.py --check-tools`。Windows 发布在编译前和打包时检查 `platforms.lock.json`，要求 Python 3.11.9、Pillow 12.1.0、zlib 1.3.1，以及默认安装目录下的 Windows SDK `10.0.26100.0/x64`。MakeAppx 和三个配套 DLL 的文件版本须为 `10.0.26100.8249`，同时核对这四个文件及三份程序集清单的 SHA-256。更新 SDK 后需复核工具版本、摘要及重复打包结果，再更新锁文件。

为复核 Windows 预览包，可在同一工具链下连续执行两次发布命令，对比各目录的 `client-build/artifacts/ZanDesk.exe`、两个便携 ZIP 和未签名 MSIX 的 SHA-256。客户端快照构建在添加版本资源、签名及计算摘要前，将新编译的未签名 x64 客户端 COFF 时间戳置零。发现证书目录、非零校验和或异常布局时停止。便携 ZIP 使用同一提交的说明、配置和版本文件，固定条目顺序、时间及权限。MSIX 在签名前固定归档时间、逐文件核对、用 MakeAppx 解包，并与便携 ZIP 比对程序、配置、依赖和许可。`*.msix.tools.json` 记录工具版本、工具摘要、解包文件名及签名前的 MSIX 摘要。`SHA256SUMS` 覆盖该记录及最终交付文件。签名与安装需单独验收。

正式构建需令 `signtool` 在 PATH 中可用，传入 `-SigningThumbprint` 和 `-TimestampServer`。额外提供 `-UpdateUrl` 指定可信 HTTPS 目录时生成 `ZanDesk.appinstaller`。用户需从该描述文件安装才能启用 Windows App Installer 启动时检查更新。发布前递增 `VERSION`，验证发布者一致性和升级路径。脚本不上传产物。预览包与正式包的应用标识隔离。

## 构建与回归

在仓库根目录使用 Bash 和带 Zan.Gui、Zan.Gui.Markup、Zan.Drawing、Zan.Security、Zan.Net、Zan.Data.Sqlite、Zan.Desktop、Zan.Json 的 Zan SDK。客户端与统一服务端均采用 100% 纯 Zan 实现，统一服务端入口在 `server/ServerMain.zan`（由根目录 `zan.proj` 及 `bash build.sh server` 统一管理）。

```bash
export ZANC=../zan-lang/build/zanc2.exe
export PYTHON=python
bash build.sh server
bash build.sh test-accounts
bash build.sh desktop
bash build.sh test
bash build.sh benchmark
bash build.sh android
bash build.sh android-x64
bash build.sh ios
bash build.sh macos-arm64
bash build.sh macos-x64
```

以上命令用于本地开发。跨平台合包请使用前文的完整构建流程。通用包的 `config/app.json` 仅含客户端 `host`、`port`。如需定制固定公钥的客户端，请从可信服务器取得连接码，将 `accountServer`、`accountPin` 同时写入源码配置，再重建各平台并核对内嵌配置。服务端发布配置取自 `config/server.json`。

`bash build.sh benchmark` 使用 `-Oz --strip` 编译合成图像基准。`local-marker` 在 1080p 办公画面中移动标记，`row-scroll` 同时更新表格各行。两者通过会话使用的 `Frames.Compress` 编码、解码并核对标记位置。`local-strip` 为测试原型，扫描同样的局部移动画面，只压缩发生变化的 32 行，多个区域变化时回退完整帧。只有成功应用的更新才推进测试基线。客户端当前仍按整帧发送。

各场景在初始帧之后统计 60 帧，`serialP95Us` 为串行处理耗时从小到大第 57 个样本，单位为微秒。分块场景计入差异比较、裁剪和合成。`meanBytes` 仅统计 JPEG 字节。结果不包含采集、传输、真实确认等待、显示与输入，无法直接推算端到端帧率或操作延迟。

客户端发布目标使用 `--publish -Oz --strip`，成品写入 `build/release/`。直接调用编译器时也需显式传入这些参数。Windows 客户端嵌入 `icons/ZanDesk.ico`。请保留 `icons/` 目录名，Zan 会自动将根目录的 `assets/` 嵌入程序。

Apple 打包使用 Python 3.9+，iOS 另需 Pillow 9.1+。`tools/package_apple.py` 根据 Mach-O 记录的目标平台、架构与最低系统版本生成包信息。

- Mac 根据处理器选择 `ZanDesk-macos-arm64.zip` 或 `ZanDesk-macos-x64.zip`，解压得到含 ICNS 图标的 `ZanDesk.app`。未完成 Developer ID 签名及公证，Gatekeeper 可能阻止启动。
- iPhone、iPad 共用 `ZanDesk.ipa`。脚本从 `icons/ZanDesk.png` 分别生成各尺寸图标。安装前须在 Apple 开发环境中使用与应用标识和设备匹配的描述文件及证书完成签名。`build/ZanDesk-raw.ipa` 仅为中间文件。
- 移动端仅支持协助他人。已内置默认地址，连接局域网时需允许本地网络访问。

三个 Apple 目标均构建完成后，运行 `python -I tests/apple.py` 检查包完整性、应用标识、架构、可执行权限、内嵌设计稿与图标尺寸。此检查需要 Pillow 和本轮构建的中间文件。

Linux 客户端包在 Ubuntu 24.04 x64 构建，要求 glibc 2.38 及以上、中文字体和 X11。解压后运行 `./ZanDesk.sh`，脚本从应用目录读取配置并选用 CPU 绘制。默认 GL 后端在本次 Xvfb 测试中出现过空白窗口。

Linux 本机构建使用支持 `-Oz` 的新版 `zanc2`、`python3` 和 `--link-mode shared --no-pkg-gen`。旧版 Linux 编译器使用 `-Os` 时实测在创建控件阶段崩溃，不能用来打发布包。Windows 工具链默认的 Linux 静态交叉链接产物不能加载 X11 共享库。跨平台构建请按前文运行 `--target linux`，内部通过 `bash build.sh linux-objects` 和 `tools/linux_client.py` 完成编译、链接和验证。

`bash build.sh server` 使用 `zanc2 --publish --link-mode static -Oz --strip` 直接静态编译纯 Zan 统一服务端（内嵌 SQLite，无外部动态库依赖）。`bash build.sh test-accounts` 先运行纯 Zan `ServerTest` 与 `DeviceTest`，再在临时目录中用回环 HTTPS 证书测试设备列表、登录同步和证书校验（Python `cryptography` 可选，缺省自动回退系统 `openssl` 与内置 DER 解析）。

`bash build.sh test` 在 `build/test/` 重编统一服务端和 `-O0` 客户端测试，运行合成 JPEG 编解码、UDP 端点隔离、邀请续租与注销、固定 ID 重连、同号校验、随机密码轮换、旧密码失效、四种模拟丢包回退、输入法提交和功能键映射、连续 5 次验证失败停用、重新邀请、停服直连、乱序重组、丢确认重试、重复输入去重、双向剪贴板、文件确认和拒收、固定密码、局域网发现及手动直连、键鼠授权与撤销测试。Windows 另用 `ZANDESK_INPUT_TEST` 编译适配器的模拟系统调用测试。需要 Python 3 标准库。测试使用临时目录、回环端口、模拟输入和合成像素，不采集用户桌面。

Android 构建还需要 Python 3.9+、JDK 17+、Android SDK Platform 和 Build Tools。通过 `ANDROID_HOME` 或 `ANDROID_SDK_ROOT` 指向 SDK，Windows 默认查找 `%LOCALAPPDATA%\Android\Sdk`。`tools/android_shell.py` 将 `client/DeskAndroidEditor.java` 编译为 Android 系统输入框适配器并与 Zan 应用壳静态合并，SDK 原文件保持不变。Android 预览包使用 SDK 调试签名。构建时以应用清单替代 SDK 通用清单，要求 Android 9 以上，仅声明网络权限，不请求媒体或存储权限。生成图标另需 Pillow 9.1 以上。
