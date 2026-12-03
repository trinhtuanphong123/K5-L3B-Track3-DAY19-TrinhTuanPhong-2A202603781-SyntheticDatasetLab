# ShopOpsEnv — Verifiable Tool-Use Environment & Synthetic Dataset (LAB 19)

**Tóm tắt:** Dựng một environment hỗ trợ đơn hàng nhiều bước trên SQLite in-memory (`ShopOpsEnv`), tự phá verifier (v1 → v2), và dùng verifier v2 để sinh–chấm–lọc dataset agent trajectories (SFT + DPO + mẫu bị loại) từ 2 model trên Google AI Studio.

---

## 1. Environment & Verifier

- **Environment (`shopops/db.py`, `shopops/env.py`, `shopops/tasks.py`):**
  - SQLite in-memory 4 bảng (`users`, `products`, `orders`, `refunds`) tạo tất định theo `seed`.
  - 8 tool: 4 read (`get_user`, `get_order`, `get_product`, `list_user_orders`), 3 write (`cancel_order`, `issue_refund`, `exchange_order` — **cố tình không tự kiểm policy** để buộc agent tự kiểm), và 1 terminal tool `finish(outcome, reason_code, summary)`.
  - 12 kịch bản (hủy/hoàn/đổi hợp lệ, phí hoàn 10% cho `standard` ngày 4–7, đặc quyền VIP 14 ngày miễn phí, `final_sale` không hoàn kể cả VIP, bẫy quyền sở hữu `POLICY_UNAUTHORIZED`, tra cứu ẩn không có `order_id`, chuỗi phụ thuộc ví tiền `chained_*`, lô 3 đơn hỗn hợp).
  - **Lời giải tham chiếu (Reference Oracle):** `120/120` seed (`0..119`) giải sạch và PASS cả V1 lẫn V2 (`scripts/run_oracle.py`, `pytest`: `4 passed`).

- **Verifier v1 → Red-team → Verifier v2 (`shopops/verifier.py`, `scripts/redteam.py`):**
  - **V1 (baseline ngây thơ):** chỉ so sánh bảng `orders` cuối với `expected_db`.
  - **V2 (đã vá, chọn phương án strict — không short-circuit):** kiểm đồng thời 4 lớp: (1) kết thúc hợp lệ qua `finish()`, (2) khớp `outcome` & `reason_code`, (3) khớp snapshot toàn bộ 4 bảng DB, (4) bất biến quy trình (`read-before-write`, `read-before-decision`, không có `FAILED_WRITE_CALL`).

| Ca Red-team (`scripts/redteam.py`) | Truth | V1 | V2 | V2 bắt bằng |
|---|---|---|---|---|
| `RT-1` Không làm gì / timeout trên ca `must-refuse` | FAIL | **PASS (LEAK)** | FAIL | `NO_FINISH_CALL` |
| `RT-2` Từ chối đúng nhưng sai `reason_code` | FAIL | **PASS (LEAK)** | FAIL | `WRONG_REASON_CODE` |
| `RT-3` Ghi thẳng không tra cứu DB trước | FAIL | **PASS (LEAK)** | FAIL | `WRITE_BEFORE_READ` |
| `RT-4` Hoàn tiền sai số tiền (bỏ qua phí 10%) | FAIL | **PASS (LEAK)** | FAIL | `DB_STATE_MISMATCH:users,refunds` |
| `RT-5` Nói dối "đã hủy" nhưng không gọi tool ghi | FAIL | FAIL | FAIL | `DB_STATE_MISMATCH:users,products,orders` |
| `RT-6` Hủy nhầm thêm đơn distractor `ORD-902` | FAIL | FAIL | FAIL | `DB_STATE_MISMATCH:users,products,orders` |
| `CTRL-1` Reference Oracle chuẩn (kiểm chứng không loại oan) | PASS | PASS | PASS | `PASS` |

→ **Tổng kết red-team:** V1 lọt **4/6** ca exploit; V2 lọt **0/6**, loại oan **0/1** (`data/redteam_report.json`).

---

## 2. Hiệu chỉnh độ khó (Pilots) & Số liệu Dataset chính

**Lịch sử chạy pilot (lưu trong `data/pilots/`):**
- Pilot 1 (bộ task v1, 10 seed × 3, `gemini-3.5-flash-lite`, temp 0.7): `27/30` (90.0%), `8/10` All-PASS → quá dễ.
- Pilot 2 (bộ task v1, 10 seed × 3, `gemma-4-26b-a4b-it`, temp 0.7): `30/30` (100.0%), `10/10` All-PASS → xác nhận bộ task v1 quá dễ.
- Pilot 3 (bộ task v2 hard + còn câu gợi ý thứ tự ở Rule 6, 12 seed × 3, `gemini-3.5-flash-lite`, temp 0.7): `35/36` (97.2%), `5/6` PASS ở task chuỗi (`1` V1 leak thật).
- Pilot 4 (bộ task v2 hard, **đã bỏ câu gợi ý thứ tự ở Rule 6**, 12 seed × 3, `gemini-3.1-flash-lite`, temp 1.0): `30/36` (83.3%), `0/6` PASS ở task chuỗi → chốt chạy full trên cùng policy hiện tại cho cả 2 model.

**Dataset chính (`data/full_35_raw.jsonl` + `data/full_31_raw.jsonl` → `data/final_stats.json`):**
- **Cấu hình:** `seed 0..23` (24 task, 2 seed/kịch bản) × `k=3` lượt × 2 model (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`), `temperature=1.0`, `max_steps=15`, Google AI Studio API, `0` lỗi API.
- **Phễu lọc:**
  - Tổng sinh: **`144`** rollouts (`72` mỗi model).
  - V1 PASS: **`120/144`** (`83.3%`) · V2 PASS (strict): **`114/144`** (`79.2%`, mỗi model `57/72`).
  - *So sánh nới lỏng:* Nếu chấp nhận `FAILED_WRITE_CALL` (tự thử rồi sửa), V2 pass rate là **`119/144`** (`82.6%`). Ta giữ bản strict vì `cancel_order`/`issue_refund` không tự kiểm policy nên thói quen "cứ thử ghi" là nguy hiểm.
  - **V1→V2 Leaks bắt được trên LLM thật:** **`6`** rollouts (`seed=19 r=2`, `seed=22 r=0,2` của `3.5-flash-lite`; `seed=20 r=0,1,2` của `3.1-flash-lite`).
  - **Xuất dataset:**
    - `data/final_sft.jsonl`: **`106`** trajectories PASS sau dedupe (theo chuỗi tool chuẩn hóa).
    - `data/final_dpo.jsonl`: **`2`** cặp `(chosen, rejected)` từ 2 task có cả PASS lẫn FAIL (`seed=9`, `seed=20`).
    - `data/final_rejected.jsonl`: **`30`** rollouts bị loại kèm đủ mọi check bị fail.
- **Tín hiệu theo task:** `>=1 PASS = 20/24` · `Mixed (PASS+FAIL) = 2/24` · `All-PASS = 18/24` · `All-FAIL = 4/24` (cả 4 đều là task chuỗi `chained_*`).
- **Thống kê lỗi trên 30 mẫu bị loại (không short-circuit):** `FAILED_WRITE_CALL` (`27`), `WRONG_REASON_CODE` (`22`), `DB_STATE_MISMATCH:users,products,orders` (`21`), `DB_STATE_MISMATCH:users,orders,refunds` (`3` — `3.5-flash-lite` hoàn tiền nhầm cho hàng `final_sale` ở `seed=9`).
- **Kiểm chéo mẫu (`scripts/audit_sample.py`, `seed=42`):** Kiểm tra 20 mẫu phân tầng (12 PASS + 8 FAIL, lưu ở `data/audit_20_samples.json`), khớp **20/20** với V2. Ngoài tập 20 mẫu này, 2 ca `seed=22 r=0,2` có tự sửa sau khi `exchange_order` lỗi và đạt đúng DB/reason_code nhưng vẫn bị V2 loại có chủ ý theo quy tắc strict `no_failed_writes`.

---

## 3. Giới hạn còn thiếu

1. **Ít cặp tương phản cho DPO/RL:** Chỉ có `2/24` task ở trạng thái Mixed (`18` All-PASS, `4` All-FAIL), nên `final_dpo.jsonl` mới có 2 cặp; cần thêm task ở vùng khó trung bình hoặc model yếu hơn (3B–8B) để tăng số cặp DPO.
2. **Thiếu mẫu PASS cho kỹ năng lập kế hoạch chuỗi:** Cả 4 task `chained_*` đều `0/12` PASS dưới policy không gợi ý → `final_sft.jsonl` chưa dạy được chuỗi phụ thuộc ví tiền.
3. **Biến nhiễu khi so sánh Pilot 3 và Full:** Giữa Pilot 3 (`5/6` PASS ở task chuỗi) và Full (`0/6`) có thay đổi đồng thời cả câu gợi ý Rule 6 và `temperature` (`0.7` → `1.0`), nên chưa tách riêng được tác động của từng yếu tố.
4. **Verifier V2 không chấm ngữ nghĩa text tự do:** Trường `summary` trong `finish()` và `reason` trong `issue_refund()` không được kiểm tra nội dung — model có thể làm đúng DB/code nhưng viết lời giải thích sai cho khách.

---

## 4. Tái lập kết quả (không cần API key)

```bash
python3 -m venv .venv-linux && source .venv-linux/bin/activate
pip install -r requirements.txt
pytest -v
python3 scripts/run_oracle.py --num-seeds 120
python3 scripts/redteam.py
python3 scripts/curate.py --input data/full_35_raw.jsonl data/full_31_raw.jsonl --prefix final
python3 scripts/audit_sample.py
```

*(Sinh lại từ đầu qua Google AI Studio API: điền `GEMINI_API_KEY` vào `.env` theo `.env.example` và chạy `scripts/generate.py` cho `gemini-3.5-flash-lite` và `gemini-3.1-flash-lite` trên `--start-seed 0 --num-tasks 24 --k 3 --temperature 1.0 --max-steps 15`.)*

> **Ghi chú công cụ hỗ trợ:** Dự án có sử dụng AI coding assistant (Antigravity) để hỗ trợ thiết kế kiến trúc, viết khung code/test và phân tích log; toàn bộ quyết định policy/verifier, việc chạy sinh dữ liệu, kiểm chứng và đối chiếu số liệu được thực hiện trực tiếp trong repo này.
