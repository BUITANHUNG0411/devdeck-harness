# Operations

## Start / stop

Start the runner for a project (default cap 12 hours):

```
scripts/start.sh <repo-dir> [max-hours]
```

If the runner is already running, the script prints `already running: dh-run-<name>` and exits 0.

Stop the running task:

```
dh stop
```

Check the unit:

```
systemctl --user status dh-run-<name>
journalctl --user -u dh-run-<name>
```

`<name>` is the project folder name, keeping only letters, digits, `_` and `-`.

## What the unit does

- The runner starts as a transient systemd user unit (`systemd-run --user`). It is not tied to the terminal.
- Sleep and idle are inhibited while it runs (`systemd-inhibit --what=sleep:idle`), so the laptop does not suspend mid-task.
- `RuntimeMaxSec` caps the run at the given hours (default 12). When the cap is reached, systemd stops the unit and the attempt is recorded as INTERRUPTED and not counted. Partial work is kept.
- The runner never powers off, reboots or suspends the machine.

## Watchdog (systemd user timer)

The watchdog checks the runner every 2 minutes (`devdeck-harness-watchdog.timer`). The harness never installs it. The owner runs these commands once, from the repo root:

```
mkdir -p ~/.config/systemd/user
cp systemd/devdeck-harness-watchdog.service systemd/devdeck-harness-watchdog.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now devdeck-harness-watchdog.timer
```

Check it:

```
systemctl --user list-timers devdeck-harness-watchdog.timer
journalctl --user -u devdeck-harness-watchdog.service
```

Remove it:

```
systemctl --user disable --now devdeck-harness-watchdog.timer
rm ~/.config/systemd/user/devdeck-harness-watchdog.service ~/.config/systemd/user/devdeck-harness-watchdog.timer
systemctl --user daemon-reload
```

The service runs `dh --repo ~/Github_Project/devdeck-harness watchdog --once`, so the repo must be at that path.

## Hướng dẫn cho chủ dự án (tiếng Việt)

**Bắt đầu chạy**

1. Mở Terminal.
2. Gõ lệnh (thay đường dẫn dự án của bạn):
   `scripts/start.sh <đường-dẫn-dự-án>`
3. Nếu máy báo `already running`, nghĩa là đang chạy rồi, không cần làm gì thêm.

**Dừng chạy**

1. Mở Terminal.
2. Gõ: `dh stop`

**Xem trạng thái**

1. Gõ: `systemctl --user status dh-run-<tên-dự-án>`
2. Muốn xem nhật ký chi tiết: `journalctl --user -u dh-run-<tên-dự-án>`

**Khi có câu hỏi cần bạn quyết định**

1. Hệ thống tạo file trong thư mục `decisions/`, tên dạng `D-....md`. Mở file `.md` để đọc câu hỏi (tiếng Việt).
2. Chọn một phương án trong danh sách, rồi tạo file trả lời cùng tên có đuôi `.answer.json` (ví dụ `D-....answer.json`) với nội dung `"choice"` là mã phương án bạn chọn.
3. Hệ thống sẽ tự đọc câu trả lời ở bước tiếp theo. Bạn không cần khởi động lại.
4. Nếu không trả lời kịp hạn (ghi trong file), hệ thống sẽ dùng phương án mặc định.

**Bật bộ giám sát tự động (làm một lần, harness không tự làm)**

1. Mở Terminal, đứng trong thư mục dự án `devdeck-harness`.
2. Gõ lần lượt từng dòng:
   `mkdir -p ~/.config/systemd/user`
   `cp systemd/devdeck-harness-watchdog.service systemd/devdeck-harness-watchdog.timer ~/.config/systemd/user/`
   `systemctl --user daemon-reload`
   `systemctl --user enable --now devdeck-harness-watchdog.timer`
3. Kiểm tra: `systemctl --user list-timers devdeck-harness-watchdog.timer`. Xem nhật ký: `journalctl --user -u devdeck-harness-watchdog.service`.
4. Muốn tắt hẳn: `systemctl --user disable --now devdeck-harness-watchdog.timer`, rồi xóa hai file `devdeck-harness-watchdog.service` và `devdeck-harness-watchdog.timer` trong `~/.config/systemd/user/`, rồi gõ `systemctl --user daemon-reload`.
