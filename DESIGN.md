# noknok — 區域網路服務掃描器 設計文件

狀態：草稿（尚未實作）　日期：2026-12-12

## 1. 目標

在區域網路上找出裝置與它們公告的服務，以 GUI 呈現：

- 左側：表格列出掃到的裝置
- 右側：點選裝置後顯示細節（位址、名稱、各協定回報的服務與屬性）
- ONVIF 裝置：可輸入帳號密碼，取得 RTSP 串流 URL

非目標（v1）：port scan、弱點掃描、封包擷取、跨網段掃描。

## 2. 技術選型

| 項目 | 選擇 | 備註 |
|---|---|---|
| GUI | PUI (`QPUIQ` 1.12) + PySide6 | `from PUI.PySide6 import *` |
| DNS-SD / mDNS | `zeroconf` | 成熟、跨平台，內含 `ifaddr` 可列舉網卡 |
| WS-Discovery | 自行實作（stdlib `socket` + `xml.etree`） | 協定小，免相依 |
| SSDP / UPnP | 自行實作 | 同上 |
| CoAP | 自行實作（stdlib `socket`） | 只需 GET、option 編碼與 Block2 |
| ONVIF SOAP | 自行實作（`urllib` + `hashlib`） | 只需 4 個呼叫，不引入 zeep |
| 環境 | `uv` 建 venv、`requirements.txt` | 本機 Python 3.15；若 PySide6 無對應 wheel 則改用 3.14 |

## 3. 探索協定

### 3.1 v1 實作

**DNS-SD over mDNS**（RFC 6762 / 6763，224.0.0.251:5353、ff02::fb）
- 先瀏覽 `_services._dns-sd._udp.local.` 取得網段上所有 service type，再逐一瀏覽各 type
- 解析每個 instance：主機名、IPv4/IPv6 位址、port、TXT 屬性
- 持續監聽，服務上線/下線即時反映
- 涵蓋：AirPlay、Chromecast、HomeKit (`_hap._tcp`)、Matter (`_matter._tcp`/`_matterc._udp`)、IPP 印表機、SMB、SSH、Home Assistant… 這些都建構在 DNS-SD 上，不需個別支援

**WS-Discovery**（OASIS，239.255.255.250:3702、ff02::c）
- 對每個網卡送出 multicast `Probe`，收 unicast `ProbeMatches`
- 取得：Endpoint UUID、Types、Scopes、XAddrs、MetadataVersion
- 沒帶 XAddrs 的回應再送 `Resolve`
- 盡力對 XAddrs 做 WS-Transfer `Get` 取得 FriendlyName / Manufacturer / Model（Windows 主機、WSD 印表機有回應；ONVIF 攝影機通常不支援，改由 Scopes 解析 `onvif://www.onvif.org/name/…`、`hardware/…`）
- Types 含 `NetworkVideoTransmitter` 或 Scopes 含 `onvif://` → 標記為 ONVIF 裝置

**SSDP / UPnP**（239.255.255.250:1900）
- 送 `M-SEARCH ssdp:all`，收回應的 `ST` / `USN` / `SERVER` / `LOCATION`
- 抓 `LOCATION` 的 device description XML：friendlyName、manufacturer、modelName、serviceList
- 涵蓋：路由器 (IGD)、DLNA、Sonos、智慧電視、DIAL

**CoAP resource discovery**（RFC 7252 / 6690，224.0.1.187:5683、ff02::fd）
- 對 All CoAP Nodes 群組送 NON `GET /.well-known/core`
- 回應為 CoRE Link Format：每個資源的路徑與屬性（`rt`、`if`、`ct`、`title`、`obs`）
- 回應過大時依 Block2 (RFC 7959) 以 unicast 續抓
- multicast 回應依規範會隨機延遲（預設 leisure 約 5 秒），收聽時間要比 WSD / SSDP 長
- 僅做未加密的 5683；CoAPS (DTLS, 5684) 不做

**輔助：ARP 表**
- 解析系統 `arp -an` 補上 MAC 位址（不主動發 ARP，僅讀取快取）

### 3.2 其他標準 / 常見的 discovery（候選，未排入 v1）

| 協定 | 傳輸 | 用途 | 評估 |
|---|---|---|---|
| NetBIOS Name Service (NBNS) | UDP 137 broadcast / node status | Windows / Samba 主機名、工作群組 | 過時；現行 Windows / NAS 已由 WS-Discovery 與 mDNS 涵蓋，不做 |
| LLMNR (RFC 4795) | 224.0.0.252:5355 | Windows 名稱解析 | 只能查名稱，無法列舉，價值低 |
| SLP (RFC 2608) | 239.255.255.253:427 | 舊印表機、VMware ESXi | 易做，裝置少 |
| NAT-PMP / PCP (RFC 6886 / 6887) | UDP 5351 → gateway | 找出閘道及外部 IP | 易做，只針對閘道 |
| ICMPv6 all-nodes ping | ff02::1 | 列出所有 IPv6 鄰居 | 需 raw socket 或呼叫 `ping6` |
| ARP sweep / ICMP ping sweep | L2 / L3 | 找出不公告任何服務的主機 | 主動掃描，需權限；可做成選項 |
| LLDP / CDP | L2 | 交換器、AP、IP 電話 | 需 pcap / root，成本高 |
| DHCP（被動監聽） | UDP 67/68 | 主機名、vendor class | 需 root 綁 port 68 |
| BACnet Who-Is | UDP 47808 broadcast | 樓宇自動化 | 工控場域才需要 |
| KNXnet/IP Search | 224.0.23.12:3671 | 樓宇自動化 | 同上 |
| EtherNet/IP ListIdentity | UDP 44818 broadcast | PLC | 同上 |
| PROFINET DCP | L2 | PLC | 需 raw socket |

廠商私有（非標準，但實務上常見）：MikroTik MNDP (UDP 5678)、Ubiquiti (UDP 10001)、TP-Link Kasa (UDP 9999)、Yeelight (239.255.255.250:1982)、Hikvision SADP、Dahua DHDiscover (UDP 37810)。

架構上每個協定是獨立的 discovery 模組（見 §5），之後新增不影響其他部分。

## 4. ONVIF：帳密 → RTSP URL

前提：WS-Discovery 已取得裝置的 device service XAddr（如 `http://192.168.1.20/onvif/device_service`）。

流程：

1. `GetSystemDateAndTime`（免認證）→ 算出裝置與本機的時間差。裝置時鐘常不準，不校正會導致認證失敗
2. `GetCapabilities`（失敗則 `GetServices`）→ 取得 Media service XAddr；有 Media2 時一併記錄
3. `GetProfiles` → 每個 profile 的 token、名稱、編碼、解析度
4. 每個 profile 呼叫 `GetStreamUri`（`RTP-Unicast` / `RTSP`）→ RTSP URL

認證：
- 預設 WS-Security UsernameToken，PasswordDigest = `Base64(SHA1(nonce + created + password))`，`created` 套用步驟 1 的時間差
- 收到 HTTP 401 時改用 HTTP Digest 重試（部分裝置只接受這種）

GUI（右側細節中，僅 ONVIF 裝置出現的區塊）：
- 帳號 `TextField`、密碼 `MaskedField`、「取得串流」按鈕
- 結果：各 profile 一列 — 名稱、編碼/解析度、RTSP URL（可選取）、「複製」、「複製（含帳密）」
- 錯誤（認證失敗、逾時、SOAP Fault）直接顯示在該區塊

帳密處理：
- 預設只存在記憶體，依裝置（Endpoint UUID）分別保存，關閉程式即消失
- 裝置回傳的 RTSP URL 不含帳密；「複製（含帳密）」才會組出 `rtsp://user:pass@host/...`，帳密做 URL encode
- 不寫入 log
- 是否持久化（系統 keychain）見 §8 待確認

## 5. 架構

```
noknok/
  main.py            進入點
  gui.py             PUI Application / Views
  store.py           裝置資料模型與合併邏輯
  discovery/
    base.py          Discovery 介面：start() / rescan() / stop()
    dnssd.py
    wsd.py
    ssdp.py
    coap.py
    arp.py
  onvif.py           SOAP client（§4）
  requirements.txt
```

### 資料模型

```
Device
  keys        合併用鍵值集合：所有 IP、主機名、Endpoint UUID
  addresses   IPv4 / IPv6
  hostnames
  mac
  names       各來源回報的名稱（含優先序，顯示最佳者）
  services    {(source, id): Service}
  first_seen / last_seen

Service
  source      "DNS-SD" | "WS-Discovery" | "SSDP" | "CoAP"
  name, type, port, url
  details     有序 key/value（TXT 屬性、Scopes、UPnP 描述、CoAP 資源清單…）
```

裝置合併：新紀錄只要任一 key（IP / 主機名 / UUID）與既有裝置相符就併入；同時命中多個裝置則把它們合併為一。這樣同一台機器的 IPv4、IPv6 與多個協定的回報會落在同一列。

### 執行緒

- 各 discovery 模組跑在背景執行緒（zeroconf 自帶；WSD / SSDP / CoAP 各一條收送執行緒；HTTP 抓取用小型 thread pool）
- 全部寫入共用的 `Store`（加鎖）
- `Store` 變動後由一條 notifier 執行緒合併事件、最多每 ~300ms 遞增一次 `state.rev`，觸發 PUI 重繪。避免掃描初期大量回應造成頻繁重繪
- ONVIF 查詢也在背景執行，結果寫回 state

## 6. GUI

```
┌──────────────────────────────────────────────────────────────────────┐
│ [重新掃描]  [篩選: ____________]                     12 台裝置 · 掃描中 │
├───────────────────────────────────┬──────────────────────────────────┤
│ IP            名稱      MAC  協定 服務│ Living-Room-Cam                 │
│ 192.168.1.1   router    …   SSDP  3 │ 192.168.1.20 · fe80::… · MAC    │
│ 192.168.1.20  Cam       …   WSD   1 │                                  │
│ 192.168.1.31  printer   …   DNS-SD 4│ ── ONVIF ──                      │
│ …                                   │ 帳號 [____] 密碼 [____] [取得串流]  │
│                                     │ main  H.264 1920x1080  rtsp://…  │
│                                     │                                  │
│                                     │ ── WS-Discovery ──               │
│                                     │ Types / Scopes / XAddrs …        │
│                                     │ ── DNS-SD ──                     │
│                                     │ _http._tcp :80  TXT …            │
└───────────────────────────────────┴──────────────────────────────────┘
```

PUI 對應：

- 外層 `Window` > `VBox`：工具列 `HBox`（`Button`、`TextField`、`Label`）+ `Splitter`
- 左：`Table` 搭配自訂 `BaseTableAdapter`，`clicked(row, col)` 設定 `state.selected`
  - PUI 的 `Table` 目前沒有「整列選取」選項，且 adapter 每次 refresh 會 reset model 而失去選取狀態。做法：在 app 內繼承 `Table`，於 `update()` 設 `SelectRows` 並依 `state.selected` 還原選取列。若覺得應該進 PUI 本體，可另外處理
  - 依 IP 數值排序；篩選比對 IP / 名稱 / MAC / service type
- 右：`Scroll` > `VBox`
  - 標頭與各協定區塊用 `Html(selectable=True)` 輸出 key/value 表格，連結可點
  - ONVIF 區塊用實際元件（`TextField`、`MaskedField`、`Button`）

「重新掃描」：重送 WSD / SSDP / CoAP probe、重讀 ARP 表。DNS-SD 持續監聽，不需重啟。不清空既有清單（以 last_seen 判斷新舊）。

## 7. 分期

1. **骨架**：Store、合併邏輯、GUI 版面、DNS-SD
2. **WS-Discovery + SSDP + CoAP + ARP**
3. **ONVIF**：帳密輸入、取得 RTSP URL
4. （之後）§3.2 的候選協定、匯出、持久化

## 8. 待確認

1. ONVIF 帳密要不要持久化（系統 keychain）？目前規劃僅存記憶體
2. v1 的協定範圍：DNS-SD + WS-Discovery + SSDP + CoAP 是否足夠？§3.2 有沒有要提前的
3. 要不要加入主動主機探索（ping / ARP sweep）以找出不公告服務的裝置？
4. `Table` 整列選取：在 app 內繼承即可，還是要加進 PUI？
5. 介面語言：中文、英文，或兩者？
