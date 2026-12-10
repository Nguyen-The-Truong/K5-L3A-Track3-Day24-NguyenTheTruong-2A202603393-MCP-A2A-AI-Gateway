# Báo cáo Day 26 · Track 3 · Nguyễn Thế Trường · 2A202603393

Fork: https://github.com/Nguyen-The-Truong/K5-L3A-Track3-Day24-NguyenTheTruong-2A202603393-MCP-A2A-AI-Gateway
Commit cuối: <điền mã commit>

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi nên không có 503. Lần chạy `dev` trước đó (cùng code) cho `requests=425`, `server_calls=425`, `retries=0`, `cache_hits=0`: mỗi khoá idempotency `(case_id, tool, args)` chỉ dùng một lần nên cache không giảm được gì. |
| `fault=0.05` | ≈ 22 (khoảng 14–30) | 0 | Mỗi lần gọi server hỏng độc lập với xác suất p = 0,05. Số retry kỳ vọng mỗi request = p + p² ≈ 0,0525, nhân 425 request ≈ 22. Một request chỉ thành lỗi khi hỏng liên tiếp 3 lần: p³ = 1,25e-4 mỗi request, nhân 425 ≈ 0,05 case. |
| `fault=0.2` | ≈ 105 (khoảng 85–125) | ≈ 2 (khoảng 0–5) | Retry kỳ vọng mỗi request = p + p² = 0,24, nhân 425 ≈ 102. Xác suất request hỏng cả 3 lần là p³ = 0,008, nhân 425 ≈ 3,4 request lỗi. Lời gọi `get_policy` dùng `try_call` (agent tự hạ cấp) nên không làm case rơi fallback; khoảng 1/4 request là policy, nên fallback ≈ 3,4 × 0,75 ≈ 2,5 case. `server_calls` dự đoán = `requests` + `retries`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day26 simulate`)

<điền bảng kết quả `day26 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
