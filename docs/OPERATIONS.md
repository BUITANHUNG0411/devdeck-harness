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

The watchdog checks one product project every 2 minutes (template unit `devdeck-harness-watchdog@NAME.timer`; NAME is the project folder name with every character outside `A-Za-z0-9_-` replaced by `-`). The harness never installs it. The owner runs one command, from this repo's root:

```
scripts/install.sh /path/to/project
```

The project must contain `harness/harness.toml`. The script links `dh` into `~/.local/bin`, writes `~/.config/devdeck-harness/NAME.env` (DH_REPO, DH_BIN), copies the units to `~/.config/systemd/user/`, enables the timer and runs one check. It is safe to run twice. Without an argument it only installs `dh` and prints instructions.

Check it:

```
systemctl --user list-timers 'devdeck-harness-watchdog@*'
journalctl --user -u devdeck-harness-watchdog@NAME.service
```

Remove it:

```
systemctl --user disable --now devdeck-harness-watchdog@NAME.timer
rm ~/.config/devdeck-harness/NAME.env
```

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

1. Mở Terminal, đứng trong thư mục `devdeck-harness`.
2. Gõ một lệnh: `scripts/install.sh <đường dẫn dự án>` (dự án phải có file `harness/harness.toml`).
3. Kiểm tra: `systemctl --user list-timers 'devdeck-harness-watchdog@*'`.
4. Muốn tắt: `systemctl --user disable --now devdeck-harness-watchdog@<TÊN>.timer`, rồi xoá `~/.config/devdeck-harness/<TÊN>.env`. TÊN là tên thư mục dự án, ký tự ngoài `A-Za-z0-9_-` đổi thành `-` (xem bằng lệnh ở bước 3).
