# VocApp Web — Home Server Deployment လမ်းညွှန် (Docker + Cloudflare Tunnel)

> ရည်မှန်းချက် — Desktop GUI နှင့် Web (`網頁`) နှစ်ခုလုံး **SQLite `資料庫` (vocabulary.db) တစ်ခုတည်း** ကို သုံးပြီး၊ Phone / iPad တို့ကနေ အိမ် WiFi နှင့် အပြင် network ကွဲများမှ ဝင်ရောက်သုံးနိုင်ရန်။

## Architecture (架構)

```
Ubuntu Home Server (Docker)
 ├─ vocapp-web container     → FastAPI 後端 + Web 前端 (port 8000)
 ├─ cloudflared container   → Cloudflare Tunnel (အပြင်မှ https:// ဖြင့် ဝင်ရန်)
 └─ vocabulary.db            → တစ်ခုတည်း (GUI နှင့် ဝေမျှ)
Desktop GUI (PySide6)        → ဆာဗာပေါ်မှာပဲ run — DB အတူတူ
```

---

## အဆင့် ၁ — Server ပေါ် ပရောဂျက်တင်ခြင်း

**နည်း A (တောင်းပါသည် — git):**

```bash
cd ~
git clone <သင်၏ repo URL> VocApp
cd VocApp
```

> ⚠️ DB ကို git ကနေ ရလျှင်လည်း — GUI က အသုံးများနေဆဲ ဖြစ်နေလျှင်
> **WAL checkpoint** အရင်လုပ်ပါ (GUI ကို ပိတ်ထားပါ သို့မဟုတ်):
> `sqlite3 vocabulary.db "PRAGMA wal_checkpoint(TRUNCATE);"`
> မဟုတ်လျှင် `vocabulary.db-wal` ထဲက နောက်ဆုံး data များ ပျောက်နိုင်သည်။

**နည်း B (ရှိပြီးသား computer ကနေ ကူးယူခြင်း — rsync):**

```bash
# ဒီ computer (GUI run နေတဲ့ machine) ပေါ်မှာ:
sqlite3 vocabulary.db "PRAGMA wal_checkpoint(TRUNCATE);"
rsync -av --exclude '.git' --exclude '.env' --exclude '__pycache__' \
  ~/Desktop/English-Chinese-MM-MeaningGUI/ youruser@SERVER_IP:~/VocApp/
```

`ornagai.db` (offline အဘိဓာန် ~56 MB, optional) ရှိလျှင် အတူကူးပါ —
web ရဲ့ auto-lookup / dictionary fallback က offline ဖြစ်သွားမည်။

---

## အဆင့် ၂ — Docker install (မရှိသေးလျှင်)

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker $USER   # ပြီးရင် logout/login ပြန်လုပ်ပါ
```

---

## အဆင့် ၃ — deploy.env ပြင်ခြင်း

```bash
cd ~/VocApp
cp deploy.env.example deploy.env
nano deploy.env
```

ပြင်ရမည့်အချက်များ:

| Key | ရှင်းလင်းချက် |
|---|---|
| `VOCAPP_WEB_PASSWORD` | Web login စကားဝှက် (**LAN တစ်ခုထဲ သုံးမည်မဟုတ်လျှင် မဖြစ်မနေ ထည့်ပါ**) |
| `VOCAPP_HOST_DATA_DIR` | `vocabulary.db` ရှိတဲ့ folder လမ်းကြောင်း (ဥပမာ `/home/youruser/VocApp`) |
| `VOCAPP_UID` / `VOCAPP_GID` | ဆာဗာပေါ်မှာ `id -u` / `id -g` ရိုက်ပြီး ထည့်ပါ — DB file ပိုင်ရှင်နဲ့ တူရမည် (GUI နှင့် container နှစ်ခုလုံး ရေးနိုင်ရန်) |
| `VOCAPP_DATABASE_URL` | Home server PostgreSQL **primary** (optional) — ဥပမာ `postgresql://user:pass@192.168.1.20:5432/vocapp`။ ⚠️ **server ရဲ့ LAN IP ကိုသုံးပါ** — `127.0.0.1` မဟုတ် (container ထဲက localhost က container ကိုယ်တိုင်ကို ညွှန်သည်)။ အလွတ်ထားရင် ရိုးရိုး SQLite အတိုင်း။ ထည့်ပြီးလျှင် `vocabulary.db` က offline fallback copy (server ပျက်ရင် ဖတ်ရုံ) အဖြစ် အလိုအလျောက် ပြောင်းသွားမည် |
| `VOCAPP_PORT` | LAN port (default `8000`) |
| `CF_TUNNEL_TOKEN` | Cloudflare tunnel token (အဆင့် ၅ တွင်) — အပြင်ကနေ မဝင်ရသေးလျှင် ချန်ထားပါ |

> သတိ — repo ထဲက `.env` ဆိုတာ **Python venv folder** ဖြစ်နေလို့
> compose env file ကို `deploy.env` ဟု သီးသန့်နာမည်ပေးထားခြင်းဖြစ်သည်။

---

## အဆင့် ၄ — Start (LAN အတွက်)

```bash
docker compose --env-file deploy.env up -d --build
```

စမ်းကြည့် — အိမ် WiFi ထဲက phone/iPad browser မှ:

```
http://SERVER_IP:8000      # ဥပမာ http://192.168.1.20:8000
```

ဆာဗာ IP ရှာရန်: `ip a | grep inet` (wlan/eth ကို ကြည့်ပါ)။

Login ကတွက် password ထည့် → `ဝင်မည်`။ GUI မှာ ထည့်ထားတဲ့ စာလုံးများ
ချက်ချင်း မြင်ရမည် (DB တူလို့ပါ)။ GUI နှင့် Web နှစ်ဖက်လုံးမှ ထည့်/ပြင်/ဖျက်လို့ရသည်။

---

## အဆင့် ၅ — Cloudflare Tunnel (အပြင် network ကနေ ဝင်ရန်)

Router port ဖွင့်စရာမလို — browser ကနေ URL ပဲ ဖွင့်ရုံ။

1. [Cloudflare Zero Trust](https://one.dash.cloudflare.com) → **Networks → Tunnels → Create a tunnel**
2. Tunnel နာမည်ပေး (ဥပမာ `vocapp`) → **Cloudflared** connector အမျိုးအစား ရွေး → token ကို copy
3. ထို token ကို `deploy.env` ရဲ့ `CF_TUNNEL_TOKEN=` ထဲ paste → save
4. Tunnel settings → **Public Hostname** ထည့်:
   - Subdomain: `vocapp` (သင့် domain ရွေး — ဥပမာ `vocapp.yourname.com`)
   - Service URL: `http://web:8000`  ← compose network ထဲက service နာမည်
5. ပြန် start:

```bash
docker compose --env-file deploy.env up -d
```

6. Phone/iPad မှ `https://vocapp.yourname.com` ဖွင့် — internet ရှိတဲ့ မည်သည့် network ကမဆို အလုပ်လုပ်မည်။ VPN app တင်စရာမလိုပါ။

> 🔒 HTTPS certificate က Cloudflare က အလိုအလျောက် ထည့်ပေးသည်။
> အပြင်က ဝင်ရလို့ login password (`VOCAPP_WEB_PASSWORD`) ကို ခိုင်မာအောင် သုံးပါ။

---

## Update / ပြင်ဆင်ခြင်း

```bash
cd ~/VocApp
git pull                      # (နည်း A သုံးလျှင်)
docker compose --env-file deploy.env up -d --build
```

---

## အရေးကြီး မှတ်ချက်များ (Data Safety)

- `vocabulary.db` က Protected Data — container ကို **mount** လုပ်တာပဲ၊ ဘယ်သောအခါမှ ဖျက်/ထည့်သွင်းပြန်ရန် မလုပ်ပါနှင့်။
- Startup မှာ rolling backup (`vocabulary_backup.db`) က GUI နဲ့ web နှစ်ခုလုံးမှ အလိုအလျောက် လုပ်နေပါသည် (fingerprint မပြောင်းလျှင် ထပ်မလုပ်)။
- DB ကို commit လုပ်မည်ဆိုလျှင် WAL checkpoint အရင် — `PRAGMA wal_checkpoint(TRUNCATE);`
- Container user နှင့် DB file ပိုင်ရှင် UID မကိုက်လျှင်: `sqlite3.OperationalError: unable to open database file` — `deploy.env` မှာ UID/GID ပြန်စစ်ပါ။

## Troubleshooting

| ပြဿနာ | ဖြေရှင်းနည်း |
|---|---|
| `required variable VOCAPP_HOST_DATA_DIR is missing a value` | `deploy.env` မဖန်တီးရသေး (သို့) `--env-file deploy.env` မပါဘဲ run ထားသည် — အဆင့် ၃ ပြီးမှ `docker compose --env-file deploy.env up -d --build` |
| `The "VOCAPP_WEB_PASSWORD" variable is not set` | အထက်နဲ့အတူပဲ — `--env-file deploy.env` ပါမှ password ရောက်မည် (မပါရင် open access ဖြစ်နိုင်လို့ သတိ) |
| Web ပေါ်မှာ ထည့်/ပြင် မရ — 503 offline | `VOCAPP_DATABASE_URL` ထည့်ထားပြီး PG မချိတ်ရ — `docker compose --env-file deploy.env logs web` မှာ အကြောင်းရင်း (LAN IP မှားနေလား / PG listen_addresses / pg_hba.conf စစ်ပါ) |
| မဖွင့်ရပါ (LAN) | `docker compose --env-file deploy.env logs web` ကြည့် — port တခြား software နဲ့ တိုက်နေလားစစ် (`VOCAPP_PORT` ပြောင်း) |
| Tunnel မချိတ်ပါ | `logs cloudflared` — token မှားနေလား / Public Hostname service က `http://web:8000` ဖြစ်မြဲလားစစ် |
| GUI မှာ DB lock ဖြစ် | SQLite WAL mode ကိုင်းတာများရန်ပြော — ခဏ GUI ပိတ်ပြီး ပြန်ဖွင့်ပါ |

---

## ပြီးပါပြီ — အသုံးပြုနိုင်ပါပြီ

- **အိမ် WiFi**: `http://SERVER_IP:8000`
- **အပြင် network**: `https://vocapp.yourname.com` (Cloudflare Tunnel)
- နှစ်ခုလုံးက DB တစ်ခုတည်း — GUI မှာ လုပ်တာ ချက်ချင်း web မှာ ပေါ်မည်။
