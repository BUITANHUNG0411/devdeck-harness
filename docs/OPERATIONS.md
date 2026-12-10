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
- `RuntimeMaxSec` caps the run at the given hours (default 12). When the cap is reached, systemd stops the unit and the attempt is counted as stopped. Partial work is kept.
- The runner never powers off, reboots or suspends the machine.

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
