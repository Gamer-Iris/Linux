<!--
######################################################################################################################################################
# ファイル   : minecraft.md
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
-->

[← README](../README.md)

## Minecraftの初期設定

`./setup.sh all`の完了後、下の準備を済ませてから他のアプリと一緒に設定します。

- Paper・BungeeCord・pluginの版は[版台帳](../platforms/settings/versions.lock.json)に従います。
- ワールド名は`world`、保存先は`world/dimensions/minecraft/`です。
- server1・2は別々のworkerを使うため、片方が止まっても残る1台には移せません。
- proxyの配置が変わっても、LAN内と外部の接続先は変わりません。

## 作業前の準備

次の値は`settings_secret.yml`に記入し、画面・作業記録・コマンドの引数には出しません。

| 項目 | 記入する内容 |
|---|---|
| `applications.minecraft.operators` | 管理者のJava名、または`bedrock:`を先頭に付けたXboxゲーマータグ |
| `applications.minecraft.whitelist` | 管理者を含めた、入場を許可する全員の名前 |
| `databases.database1` / `database2` | 各serverのBlueMapとGreetMateが共用するDB名、ユーザー、パスワード |
| `databases.database3` | proxyと両serverのLuckPermsが共用するDBの認証情報 |
| `databases.oss` | LuckPermsの保存方式（MariaDBの場合は`mariadb`） |
| `app_secrets.minecraft.rcon_password_server1` / `server2` | 各serverに別々に決めたRCONパスワード |
| `github.token` | 初回のGreetMate Releaseまたは照合用のビルド記録がない場合に必要<br>Linuxを対象にActionsのRead and write権限を持つPAT |

- Bedrockは`BE_`を外し、`bedrock:`の後に空白を含む元のゲーマータグを書きます。
- Java連携時は連携先のUUIDを使うため、照合できなければログインと名前を確認して再実行します。
- MinecraftのEULAへの同意と、BlueMapによるMojangの描画データ取得条件を事前に確認します。
- 初期設定中は`./setup.sh minecraft-maintenance`など他の運用操作を始めません。

**初回と再実行**

ubuntu-101の管理ユーザーで実行し、対象を確認して`yes`と入力します。

```bash
cd ~/Linux/platforms/setup
./setup.sh apps
```

## 自動で行う内容

- 3台・PVC・PV・CephFSと固定版JARを照合し、必要ならGreetMateをmainでビルドします。
- 既存Releaseは上書きせず、ビルド結果のSHA-256が一致しなければ止まります。
- proxyと両serverの停止中に3つのPVCを退避し、起動確認後にだけ同期と定期Jobを戻します。

JAR・ワールド・管理者・PVCの相違や容量不足があれば削除せずに止まります。<br>
`~/.local/state/linux-setup/minecraft/`の退避とは別に[外部保存と復元検査](operations.md#proc-6)が必要です。

**設定だけを適用し直すとき**

1. 設定値を変えた場合は先に[apply-settings](operations.md#通常の設定を変更する)を実行します。
2. 全体なら`./setup.sh apps --minecraft-config all`で退避後に設定を適用します。<br>
    個別なら`all`を次のいずれかに替えます。
    - `server`、`bluemap`、`geysermc`、`luckperms`、`chunky`、`lunachat`

初回に導入したJARや資源のdatapackは再導入しません。<br>
任意のspawnを後から作った場合は`bluemap`で地図を追加します。

<a id="db-init"></a>
## DB初期化（GreetMate）

`apps`が3テーブルとrole 0〜4を作り、両serverで管理者にrole 4、opと管理権限を付けます。<br>
既存テーブルの構造が違えば止まるため、初期化用SQLやゲーム内コマンドは手入力しません。

<a id="plugin-settings"></a>
## DB・plugin設定

- BlueMapの地図は各serverのDB、LuckPermsの権限は共通DBに保存します。
- Geyserの`java.auth-type`は`floodgate`で、proxyで作った鍵は表示しません。
- JavaはTCP 25565、BedrockはNetherNet用にTCP・UDP両方の19132を使います。
- `applications.minecraft.public_ipv4: auto`では5分ごとに外部IPv4を確認します。<br>
  変化時のみ再起動してGeyserに反映し、保守中なら後で再試行します。
- 固定の公開IPv4を指定する場合も、LAN内外の接続を確認します。

## ルーターでの公開準備

1. 回線の契約で公開IPv4とポート転送を使えるか確認します。<br>
    transix・クロスパスなどで使えない場合は、再設定せず契約条件を確認します。
2. 転送先は`network.service_ips.minecraft_proxy`の固定IPです。<br>
    DHCPでほかの機器に割り当てないようにします。
3. 取扱説明書で「ポート転送」「ポート変換」「仮想サーバー」などを探します。
4. 外部で受けるportとプロトコル、転送先のLAN側IPとportを指定します。<br>
    初回に次の3件だけを登録し、登録済みの分は追加しません。

| Internet側のport | protocol | LAN側のport |
|---|---|---|
| 25565 | TCP | 25565 |
| 19132 | TCP | 19132 |
| 19132 | UDP | 19132 |

登録一覧で3件の外側とLAN側のport、プロトコル、転送先IPを確認します。<br>
停止中も登録とLAN内の接続を保ち、外部通信は公開時だけVMで許可します。

- UPnPやほかのルーター設定は変えず、server1・server2へ直接転送しません。
- RCON、SSH、Proxmox、DB、各管理画面など、ほかのportは転送しません。

### 設定例（バッファロー WSR-1800AX4の場合）

画面名は機種やファームウェアで異なるため、取扱説明書に合わせて読み替えてください。<br>
この機種の操作と制限は[バッファローの公式説明](https://www.buffalo.jp/s3/guide/wsr-1800ax4/99/ja/index.html?Chapter2=&h_class=h3anc3)で確認できます。

1. 「詳細設定」→「ルーターセキュリティー」→「ポート変換」を開きます。
2. 「ポート変換の新規追加」で「グループ」を「新規追加」にします。<br>
    名前を空欄にするとGroup01などが自動で付きます。
3. Internet側は「エアステーションのInternet側IPアドレス」を選びます。
4. 「プロトコル」で「TCP/UDP」を選びます。<br>
    「任意のTCPポート」か「任意のUDPポート」を選び、表の番号を入れます。
5. 「LAN側IPアドレス」にproxyの固定IP、「LAN側ポート」に同じ番号を入れます。
6. 「新規追加」を押し、「ポート変換登録情報」で3件を確認します。

## 利用開始の確認

1. 作業者が対応する自動接続プログラムで、LAN内と別回線の両方から確認します。<br>
    別回線はテザリングや別の場所の回線などから1つ選びます。
2. Java・Bedrockでproxyから両serverへ移動し、許可した利用者だけが入れることを確かめます。
3. op、GreetMateの管理コマンド、参加・退出通知、両BlueMapの3種類ずつの地図を確認します。

1. [公開手順](setup.md#tunnel-open)と確認試験の項目書に従い、資材の単体検査と区別します。
2. 入場を実測できなければ未確認とし、応答や未認証の拒否だけで合格にしません。<br>
    利用者に操作を頼んだり、Microsoftの実アカウントを預かったりしません。

## 途中失敗からの復旧

1. 処理名と`~/.local/state/linux-setup/logs/`の所有者限定の記録を確認します。
2. レビュー担当にはパスワードなどを伏せた記録だけを渡します。
3. 停止状態・保守の印・退避を保ち、設定や通信を直して`./setup.sh apps`を再実行します。<br>
    停止の失敗にも注意し、印の手動削除や強制起動はしません。

[パスワード変更](operations.md#proc-13)は初期設定のやり直しで代用しません。<br>
[復元](operations.md#proc-6)では復元元と変更対象を確認します。

## 定期運用と退避の整理

1. 公開前に`./setup.sh operations`でPVC・DBの外部保存と復元を確認します。
2. `./setup.sh cleanup-initial`で初回退避の削除対象を確認します。<br>
    承認する場合だけ`DELETE INITIAL BACKUPS`と入力します。<br>
    初期設定前には戻せなくなります。

- [起動・停止・復元](operations.md#proc-7)と[資源の更新・中断後の再開](operations.md#資源dimensionを更新する)は運用手順に従います。
- 基準保存と入替えは資源3種類に限り、検証値が不明なら停止を保って旧版の場所を確認します。
- [毎日の点検とAIの運用](operations.md#定期的な安全確認)ではPaper・pluginの公開情報だけを扱い、worldとプレイヤーデータは対象外です。
- GreetMate変更時は入力、権限、SQLとログへの混入を確認します。

## 資源ワールドへの入場

`apps`が両serverの`world/datapacks/linux-resources`に資源3種類を配置します。<br>
通常・ネザー・エンドの標準生成と各worldのseedを使い、読み込めなければ止まります。

管理者は対象serverで先にspectatorにし、移動先の`/execute`を1行だけ使います。

```text
/gamemode spectator
/execute in minecraft:resource run tp @s 0 100 0
/execute in minecraft:resource_nether run tp @s 0 100 0
/execute in minecraft:resource_the_end run tp @s 0 100 0
/execute in minecraft:overworld run tp @s 0 100 0
```

1. 通常worldで安全を確認してから元のゲームモードに戻します。
2. 入場者・管理者の追加は`settings_secret.yml`を直し、[apply-settings](operations.md#通常の設定を変更する)で反映します。<br>
    一般用のポータルや移動UIはなく、入場者には管理権限を配りません。
3. [恒久的な解除](operations.md#入場者と管理者を恒久的に外す)も設定から行います。<br>
    ゲーム内で外しただけでは、次の設定反映で戻ることがあります。
