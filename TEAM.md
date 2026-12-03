# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `TrinhTuanPhong`
- Lớp: `L3B`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): Repo `K5-L3B-Track3-DAY19-TrinhTuanPhong-2A202603781-SyntheticDatasetLab`
- Task nhóm chọn: `ShopOpsEnv` — Agent hỗ trợ đơn hàng nhiều bước (hủy, hoàn tiền có phí/VIP/final-sale, đổi hàng, kiểm tra quyền sở hữu, xử lý chuỗi phụ thuộc số dư ví) trên SQLite in-memory.

## Thành viên

Họ tên đầy đủ và MSSV của mọi thành viên. Nhóm một người chỉ điền dòng 1; nhóm hai người để trống dòng 3.

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Trịnh Tuấn Phong | 2A202603781 | Toàn bộ (Environment, Verifier + Red-team, Dataset & README) |
|   2 | | | |
|   3 | | | |

## Cá nhân

## TrinhTuanPhong-2A202603781

### Phần việc phụ trách

Phụ trách cả Phần 1 (environment, task generator + reference oracle, verifier v1/v2, red-team suite) và Phần 2 (chạy pilot hiệu chỉnh độ khó, sinh 144 rollouts qua Google AI Studio, chấm/lọc/dedupe dataset, kiểm chéo 20 mẫu và viết README).

- Phần 1: `shopops/db.py`, `shopops/env.py`, `shopops/tasks.py`, `shopops/verifier.py`, `scripts/run_oracle.py`, `scripts/redteam.py`, `tests/test_shopops.py`.
- Phần 2: `scripts/generate.py`, `scripts/curate.py`, `scripts/audit_sample.py`, `data/full_35_raw.jsonl`, `data/full_31_raw.jsonl`, `data/final_*.jsonl`, `data/final_stats.json`, `data/redteam_report.json`, `data/audit_20_samples.json`, `README.md`.

### Đóng góp cụ thể

- **Task & Environment:** Dựng `ShopOpsEnv` với SQLite in-memory 4 bảng (`users`, `products`, `orders`, `refunds`), 8 tool (3 write tool cố tình không tự kiểm policy để agent tự suy luận), và 12 kịch bản sinh tất định theo `seed`. Reference Oracle giải sạch `120/120` seed (`0..119`).
- **Verifier & Red-team:** Dựng `verify_v1` (chỉ so bảng `orders`) và 6 ca exploit trong `scripts/redteam.py` (không làm gì trên ca `must-refuse`, sai `reason_code`, ghi trước khi đọc, hoàn tiền quên trừ phí 10%, nói dối không gọi tool, sửa nhầm đơn distractor) + 1 ca control. V1 bị lọt `4/6` ca; sau khi vá lên `verify_v2` (kiểm `finish()`, `outcome`/`reason_code`, snapshot đủ 4 bảng, `read-before-write` và strict `no_failed_writes`, không short-circuit), V2 chặn `6/6` exploit và loại oan `0/1`.
- **Dataset (sinh → chấm → lọc):** Sau 4 lần pilot hiệu chỉnh độ khó (từ bộ v1 pass 90–100% lên bộ v2 hard bỏ gợi ý thứ tự), chạy chính thức `24` task (`seed 0..23`) × `3` lượt × `2` model (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `temperature=1.0`, `0` lỗi API) = `144` rollouts. V1 PASS `120/144` (`83.3%`), V2 PASS strict `114/144` (`79.2%`, bắt được `6` ca V1 leak thật từ LLM; nếu nới lỏng cho phép failed write thì đạt `119/144`). Giữ `106` trajectories SFT sau dedupe (`data/final_sft.jsonl`), `2` cặp DPO (`data/final_dpo.jsonl`), và `30` mẫu bị loại kèm đủ lý do (`data/final_rejected.jsonl`).
- **Công cụ AI hỗ trợ:** Có sử dụng AI coding assistant (Antigravity) để hỗ trợ thiết kế, viết code/test và phân tích log; đã ghi rõ trong `README.md`.

### Bằng chứng

- Các file code, test và dataset trong repo (liệt kê ở trên) và lịch sử git commit.
- Lệnh tái lập toàn bộ số liệu không cần API key:
  - `pytest -v` (`4 passed`)
  - `python3 scripts/run_oracle.py --num-seeds 120` (`120/120` solved)
  - `python3 scripts/redteam.py` (V1 leaks `4/6`, V2 leaks `0/6`, V2 FN `0/1`)
  - `python3 scripts/curate.py --input data/full_35_raw.jsonl data/full_31_raw.jsonl --prefix final` (`144` rollouts, `114` V2 PASS, `106` SFT deduped, `2` DPO, `30` rejected)
  - `python3 scripts/audit_sample.py` (`20` mẫu kiểm chéo lưu ở `data/audit_20_samples.json`)
- Phần còn hạn chế (ít cặp DPO: `2/24` task Mixed; `0%` PASS trên 4 task `chained_*`; V2 không chấm ngữ nghĩa text tự do) đã được ghi rõ trong mục 3 của `README.md`.
