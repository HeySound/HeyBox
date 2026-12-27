# HeyBox 内置音桥助手

`heybox-music` 是 HeyBox 专用的独立 Go 程序。每次从标准输入接收一条命令，向标准输出返回一份结果后退出。程序不监听端口，不启动管理页，不扫描网关，也不需要另装音桥。飞牛音乐本身仍需安装、启动并建好曲库。

## 绑定和授权

1. 在飞牛的管理设置核对本机 **HTTPS 管理端口**。只有显式选择读证书时，`certificate` 才向 `127.0.0.1` 的指定端口建立 TLS 连接。它检查证书有效时间并返回叶证书公钥的 SHA-256 指纹，不发送 HTTP 请求。读取证书不代表已经信任该身份。
2. 通过独立可信渠道核对该公钥指纹。这里取 `SubjectPublicKeyInfo` 的 DER 字节，结果为 64 位小写十六进制。已有可信 PEM 格式的网关证书时，可在本地计算并比对。

   ```sh
   openssl x509 -in gateway.pem -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256
   ```
3. 只有主动提交 `bind` 才会用该端口和指纹连接本机 HTTPS 网关。每次 TLS 握手都检查公钥和有效时间。启用设备访问码时，先校验访问码。未启用时留空，直接请求音乐初始化状态。成功后只发一次飞牛音乐登录请求。请求沿用上游的密码表示方式。没有 HTTP 降级、端口探测、代理、跳转或自动重试。若证书公钥已变更，请重新核对。
4. 登录成功后，在 `TRIM_PKGETC/music/` 中以 AES-GCM 加密保存音乐会话令牌。随机密钥 `session.key` 和密文 `session.enc` 分开存放，目录权限 0700，文件权限 0600。使用同一把密钥重绑时原子替换密文，登录或写入失败不会覆盖原绑定。账号、密码、访问码、用户资料和歌词不保存。能同时读取密钥和密文的人也能使用这个会话，请保护应用目录及备份。
5. `status` 仅确认本地有可读令牌。`ping` 通过本机套接字核验会话。失效时请主动重绑。`unbind` 清除本机令牌和密钥，不调用服务端注销。已开始的请求和其他设备上的会话可能仍然有效。

## 子进程协议

标准输入为单个 UTF-8 JSON 对象，最大 32 KiB。`op` 是操作名，`args` 的参数值都是字符串。仅在标准输入中传递凭据，不放入命令行、环境变量、日志或示例。程序只读取 `TRIM_PKGETC` 指向的应用私有目录，无需读取 HeyBox 的设置文件。示例使用通用端口，仅说明格式。

```json
{"op":"certificate","args":{"port":"8443"}}
```

| 操作 | 参数 | 成功返回 |
| --- | --- | --- |
| `certificate` | `port` | `{"spki":"…"}` |
| `bind` | `port`、`spki`、`username`、`password`，可选 `accessCode` | `{"bound":true}` |
| `status`、`unbind` | 无 | `{"bound":true}` 或 `{"bound":false}` |
| `ping` | 无 | OpenSubsonic 成功状态 |
| `search3` | `query`、`songCount`，只返回曲目 | `searchResult3.song` |
| `getRandomSongs` | `size` | `randomSongs.song` |
| `getStarred2` | `size` | `starred2.song` |
| `getPlaylists` | 无 | `playlists.playlist` |
| `getPlaylist` | `id` | `playlist.entry` |
| `stream` | `id` | 原始媒体字节，无 JSON 包装 |

数据操作只使用 `/var/run/trim_music.socket` 上的授权 GET 请求。地址不能通过参数或环境变量更改。如果权限不足，请检查飞牛音乐是否允许包用户访问套接字。查询返回 `subsonic-response` 对象，曲目只含标识、标题、歌手，歌单只含标识和名称。单次最多返回 100 首歌或 5,000 个歌单。随机播放从曲库首页抽样。检索接口返回参数错误时，在前 5,000 条可见曲目中按标题或歌手过滤。`getPlaylist` 只读取歌单曲目，不读取所有者资料。

绑定限时 20 秒，取流 30 秒，其他操作 8 秒。曲库 JSON 输入上限 8 MiB，结果上限 1 MiB。助手在内存中检查完整音频再交付，媒体上限 64 MiB。失败以非零状态退出，标准输出仅包含带固定中文提示的 `error` 字段，不透传上游错误正文。调用方应先核对退出码再解码音频。

## 源码、许可与构建

本目录包含构建助手所需的完整 Go 源文件、模块描述和测试。沿用音桥的 [GNU Affero General Public License v3](LICENSE)，并保留其[第三方名称与标识说明](THIRD_PARTY_NOTICES.md)。不附带上游播放器图标。发行时请随助手提供本目录对应版本的源码、构建方法、许可证和修改说明，并在面向网络用户的管理页提供相应源码入口。

上游为 [qianlipp/fn-music-bridge](https://github.com/qianlipp/fn-music-bridge/tree/ad9ce203cbb7fdb54f9404a7abb2df605893f388)，对应音桥 1.0.7。HeyBox 于 2026-12-28 做了下列裁剪和修改。

| 当前文件 | 来源与变更 |
| --- | --- |
| `go.mod`、`internal/api/signer.go` | 沿用上游 `api` 模块和原签名器。签名器逐字节保留，SHA-256 为 `8294ddb1c6d74ec7c0b032f68fec31e6f3702af1caa016be3c8cdf770440d65e` |
| `internal/api/config.go` | 仅保留上游 `api/internal/api/config.go` 的公开客户端常量 |
| `internal/api/desktop.go` | 基于本机版 1.0.7-2 的 `desktop.go` 和上游 `service/internal/service/api.go`。加入显式读证书、指定端口及未启用访问码的绑定流程，删除自动选址和配置注入 |
| `internal/api/music.go` | 从上游 `api/internal/api/{upstream,routes,response}.go`、`service/internal/service/{server,mapper,values}.go` 提取固定只读路由、请求和映射，缩小响应字段 |
| `cmd/heybox-music/{store,vault}.go` | 沿用上游 `service/internal/service/{auth,vault}.go` 的设备标识、加解密和原子写入函数。仅保存一个令牌，增加跨进程更新互斥 |
| `cmd/heybox-music/main.go`、`main_test.go` | HeyBox 的单次调用入口及模拟 HTTPS 和 Unix 套接字测试 |

在本目录使用 Go 1.23 或更高版本。只依赖标准库，测试使用临时回环 HTTPS 网关和模拟 Unix 套接字。下列命令不会连接真实 NAS 或音乐服务。

```sh
export GOTOOLCHAIN=local GOPROXY=off GOWORK=off
go test -count=1 ./...
go vet ./...
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -o heybox-music ./cmd/heybox-music
```
