#!/usr/bin/env bash
# تفعيل «الحجز بضغطة» على الـ Pi (بعد تنصيب pi_setup.sh)
# التشغيل:  cd ~/termin-watch && git pull && bash book_setup.sh
set -euo pipefail
APP_DIR="$HOME/termin-watch"
cd "$APP_DIR"

[ -f termin.env ] || { echo "!! شغّل pi_setup.sh أولاً"; exit 1; }

echo "==> بيانات الحجز (تُحفظ على الـ Pi فقط: $APP_DIR/profile.json)"
.venv/bin/python termin_book.py --setup

# أزرار «احجز» في تنبيهات المراقب
grep -q '^BOOK_BUTTONS=' termin.env && sed -i 's/^BOOK_BUTTONS=.*/BOOK_BUTTONS=1/' termin.env \
  || echo "BOOK_BUTTONS=1" >> termin.env

echo "==> خدمة البوت"
sudo tee /etc/systemd/system/termin-bot.service > /dev/null <<UNIT
[Unit]
Description=Termin Watch - booking bot (Telegram)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/termin.env
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/termin_book.py
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now termin-bot
sudo systemctl restart termin-bot termin-watch

echo
echo "================================================"
echo " تم! أرسل /test للبوت في Telegram لتجربة بدون حجز."
echo " السجل:  journalctl -u termin-bot -f"
echo " تعديل البيانات:  .venv/bin/python termin_book.py --setup"
echo "================================================"
