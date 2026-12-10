# Báo cáo Day 26 · Track 3 · Nguyễn Thế Trường · 2A202603393

Fork: https://github.com/Nguyen-The-Truong/K5-L3A-Track3-Day24-NguyenTheTruong-2A202603393-MCP-A2A-AI-Gateway
Commit cuối: xem `git log` của nhánh `main` (commit bài nộp nằm sau commit dự đoán `c216aab`)

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `c216aab` (trước mọi lần chạy `fault=0`, `fault=0.05`, `fault=0.2`; lần chạy `dev` trước đó cùng `fault=0` chỉ dùng để dựng workflow)

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi nên không có 503. Lần chạy `dev` trước đó (cùng code) cho `requests=425`, `server_calls=425`, `retries=0`, `cache_hits=0`: mỗi khoá idempotency `(case_id, tool, args)` chỉ dùng một lần nên cache không giảm được gì. |
| `fault=0.05` | ≈ 22 (khoảng 14–30) | 0 | Mỗi lần gọi server hỏng độc lập với xác suất p = 0,05. Số retry kỳ vọng mỗi request = p + p² ≈ 0,0525, nhân 425 request ≈ 22. Một request chỉ thành lỗi khi hỏng liên tiếp 3 lần: p³ = 1,25e-4 mỗi request, nhân 425 ≈ 0,05 case. |
| `fault=0.2` | ≈ 105 (khoảng 85–125) | ≈ 2 (khoảng 0–5) | Retry kỳ vọng mỗi request = p + p² = 0,24, nhân 425 ≈ 102. Xác suất request hỏng cả 3 lần là p³ = 0,008, nhân 425 ≈ 3,4 request lỗi. Lời gọi `get_policy` dùng `try_call` (agent tự hạ cấp) nên không làm case rơi fallback; khoảng 1/4 request là policy, nên fallback ≈ 3,4 × 0,75 ≈ 2,5 case. `server_calls` dự đoán = `requests` + `retries`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Đối chiếu với `results/runs.csv` (điều kiện đã nêu trong từng ô, 100 case, `day24 mock-server` khởi động lại với từng `--fault-rate`):

| Điều kiện | `retries` dự đoán / đo | `fallback_cases` dự đoán / đo | Kết luận |
|---|---|---|---|
| `fault=0` | 0 / 0 | 0 / 0 | Đúng. |
| `fault=0.05` | ≈ 22 (14–30) / **33** | 0 / 0 | `retries` **sai**, ngoài khoảng dự đoán. |
| `fault=0.2` | ≈ 105 (85–125) / 97 | ≈ 2 (0–5) / 3 | Đúng, nằm trong khoảng. |

Chỗ sai là `retries` ở `fault=0.05`. Công thức p + p² mỗi request không sai: log audit của server cho `fault=0.05` ghi 34 lỗi 503 trên 458 lời gọi server, tức tỷ lệ lỗi thực tế 7,4% thay vì 5%. Với phân phối nhị thức n = 458, p = 0,05 thì độ lệch chuẩn ≈ 4,7 lỗi, nên 34 lỗi cao hơn kỳ vọng 22,9 khoảng 2,4 độ lệch chuẩn. Tôi kết luận lần chạy này gặp may rủi (mẫu chỉ 425 request, một lần chạy cho mỗi điều kiện), chứ không phải cơ chế retry khác dự đoán. Khoảng dự đoán 14–30 của tôi quá hẹp (khoảng ±2σ quanh 22) khi chỉ chạy một lần. Ở `fault=0.2` tỷ lệ lỗi thực tế 101/517 = 19,5%, sát 20%. Phần dự đoán `fallback_cases` ở `fault=0.2` đúng chủ yếu nhờ số mẫu lớn hơn.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `3afeb98166c5` | 425 | 425 | 0 | 0 | 0 |
| `fault=0.05` | `3afeb98166c5` | 425 | 458 | 33 | 1 | 0 |
| `fault=0.2` | `3afeb98166c5` | 420 | 517 | 97 | 4 | 3 |

Giải thích bằng số (mỗi so sánh nêu metric và điều kiện, trên 100 case, mỗi điều kiện một lần chạy):

- **Retry che được lỗi tới mức nào?** Ở `fault=0.05`, server trả 34 lỗi 503, trong đó 33 được retry thành công hoặc tiếp tục retry và chỉ 1 request hỏng cả 3 lần (`failures=1`). Case đó không rơi fallback (`fallback_cases=0`) vì request hỏng là `get_policy`, gọi bằng `try_call`: agent vẫn kết luận bằng luật đã biết và hạ confidence. Ở `fault=0.2`, server trả 101 lỗi; 97 lỗi được retry (`retries=97`) và 4 request hỏng cả 3 lần (`failures=4`). Tỷ lệ request hỏng vĩnh viễn là 4/420 ≈ 1,0%, gần mức lý thuyết p³ = 0,8%. Retry vì vậy cứu được 97 trên 101 lỗi (96%) ở `fault=0.2`, và 33 trên 34 (97%) ở `fault=0.05`.
- **Lúc nào bắt đầu có fallback?** Trong 3 lần chạy, `fallback_cases` bằng 0 ở `fault=0` và `fault=0.05`, rồi lên 3 ở `fault=0.2`. Fallback chỉ xuất hiện khi một nguồn bắt buộc hỏng liên tiếp 3 lần; xác suất đó là p³ = 1,25e-4 mỗi request ở 0,05 (≈ 0,05 case cho 425 request) và 8e-3 ở 0,2 (≈ 3,4 request). Tôi suy ra (từ `failures=4` và `fallback_cases=3`) rằng 1 trong 4 request hỏng là `get_policy`, được agent hạ cấp thay vì fallback.
- **Vì sao `server_calls` > `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm lời gọi logic của agent; `server_calls` đếm cả những lần gọi lại sau lỗi. Cache idempotency không giúp được gì ở đây (`cache_hits=0` ở cả 3 lần, vì mỗi khoá `(case_id, tool, args)` chỉ được hỏi một lần). Nên `server_calls = requests + retries`: 425 + 33 = 458 ở `fault=0.05` (+7,8%), 420 + 97 = 517 ở `fault=0.2` (+23,1%). `requests` ở `fault=0.2` là 420 chứ không phải 425 vì 3 case fallback dừng sớm, bỏ qua các lời gọi còn lại của case đó.
- **Case nào bị fallback ở `fault=0.2`, ảnh hưởng gì tới kết luận?** `L3A_MOCK_019` (hỏng ở `get_order`): kết luận fallback vẫn là `insufficient_evidence`, giống đáp án đúng của case (đơn không tồn tại), nhưng output không còn trích ref `found=false` làm bằng chứng. `L3A_MOCK_029` (hỏng ở `get_order`): case thật là `payment_mismatch` thu thừa 13,05 BRL (154,74 đã thu − 141,69 tiền hàng + ship) mà fallback hoàn 0 BRL, tức mất kết luận và mất khoản hoàn. `L3A_MOCK_021` (hỏng ở `get_shipment`): case thật là `late_delivery_logistics` với phí ship hoàn 14,10 BRL và có `data_conflicts`, bị thay bằng `insufficient_evidence`. Hai trong ba case fallback sai về nghiệp vụ và cần người xử lý tay (`ESCALATE_TO_MANUAL_REVIEW`), không có số tiền nào bị hoàn nhầm.

Lần chạy cuối (`final`, server không lỗi, cùng code) có `requests=425`, `server_calls=425`, `retries=0`, `fallback_cases=0`; bài nộp chấm theo lần chạy này.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả `day24 simulate` (giả lập offline, không cần mạng; `calls` là số lời gọi tới nguồn):

| Kịch bản | Naive | `calls` | Resilient | `calls` | `retry` | `dedup` | Ghi chú |
|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | naive: `TimeoutError` ở `get_payments` |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | naive: `RuntimeError` 503 ở `get_order` |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | resilient cắt bằng `call_timeout` rồi retry |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | `transient` → `insufficient_evidence` |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | không retry |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | `invalid_response` → `insufficient_evidence` |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | dedup 3 lời gọi trùng |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | qua provider phụ |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | qua provider phụ |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule fallback |

Kịch bản `server_503_twice`: naive gọi `get_order` một lần, nhận 503 và crash cả lần chạy sau 1 lời gọi. Resilient dùng 4 lời gọi (2 lần retry, lần thứ 3 của `get_order` thành công, rồi tới lời gọi kế tiếp) và hoàn thành. Cơ chế sửa là `ResilientGateway._call_with_retry` trong `resilience.py`: `classify()` xếp lỗi chứa "503" / "unavailable" vào `ErrorKind.TRANSIENT`, vòng lặp retry tối đa `max_attempts=3` lần với `RetryPolicy.delay()` (exponential backoff, base 0,5 giây, ±25% jitter). Kịch bản `duplicate_calls`: naive gọi nguồn 5 lần, resilient chỉ 2 lần; `idempotency_key()` (SHA-256 của `case_id`, tool, args) cho phép `call()` trả kết quả đã cache hoặc nhập vào lời gọi đang chạy (`dedup=3`).

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence. Ref ở đây là ref của lần chạy `final` (có trong `submission.zip`).

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?" Không nói rõ vấn đề gì, không có số tiền.
- **Agent và tool:** coordinator giao `LOOKUP_ORDER` cho `order-agent`, agent gọi `get_order(order_id=17730abf...)`. Server trả evidence bình thường `ev_MOCK_AaHCz-TgLJ0AVQ79cthL88-EKMWQIoul` với `data.found=false` và cảnh báo `entity not found in source system`. Agent dừng ở đây, `handoff` với `ORDER_NOT_FOUND`; không gọi `get_order_items`, `get_payments`... vì không có đơn để hỏi tiếp.
- **Kết luận:** `primary_issue=insufficient_evidence`, `case_status=needs_investigation`, confidence 0,25, hoàn 0 BRL, hành động `ESCALATE_TO_MANUAL_REVIEW` và `VERIFY_ORDER_ID_WITH_CUSTOMER`. Output trích đúng một ref, chính là evidence `found=false`.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence **có** và nói ngược lời khách (ví dụ shipment giao đúng hạn). Ở đây không có bản ghi đơn nào để mâu thuẫn hay xác nhận lời khách, nên đúng là thiếu evidence chứ không phải khách sai. Cả 9 case dạng này (007, 019, 027, 028, 031, 036, 042, 061, 079) đều trả `found=false` ở mọi tool.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** "Order be8e8221... arrived 22 days late. I want compensation."
- **Agent và tool:** `order-agent` gọi `get_order` (`...6H61eb`) và `get_order_items` (`...Y94Efa`); `payment-agent` gọi `get_payments`, thấy 1 capture 44,09 BRL bằng đúng tiền hàng + ship (`PAYMENT_CLEAN`, không trích dẫn); `shipment-agent` gọi `get_shipment` (`...cT3nul`) và thấy hai nguồn lệch: `order.order_delivered_customer_date` = 2018-01-08 17:35:24, nhưng `shipment.delivered_at` = 2018-01-09 19:35:24. `policy-agent` gọi `get_policy(late_delivery)` (`...jj4kew`) và `get_policy(data_sources)` (`...ypsk09`), policy nói carrier tracking (shipment) có thẩm quyền hơn bản ghi order cho ngày giao.
- **Kết luận:** dùng ngày của shipment: giao 2018-01-09, hẹn 2017-12-18, trễ 22 ngày lịch (khớp lời khách). Hãng vận chuyển bàn giao lúc 2017-11-29 18:59 trước hạn `shipping_limit_date` 2017-12-04 03:31, nên trách nhiệm thuộc nhà vận chuyển: `late_delivery_logistics`, bên chịu trách nhiệm `logistics_provider` `carrier_loggi`, hoàn phí ship 14,10 BRL, confidence 0,87 (0,92 trừ 0,05 vì có xung đột nguồn). `data_conflicts` ghi `field=delivered_at`, `sources=[order, shipment]`, `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`. Output trích 5 ref (order, items, shipment, 2 policy) và verifier ghi `PASS`.
- **Tác động của xung đột:** ở case này cả hai nguồn đều cho kết luận "trễ", chỉ khác một ngày, nên xung đột không đổi `primary_issue`; số ngày trễ (22 theo shipment so với 21 theo order) có thể đổi kết quả ở case mà đơn giao sát ngày hẹn.

### 3.3 Một case tôi không chắc: `L3A_MOCK_094`

- **Lời khách:** "Order 3ad043d1... arrived 18 days late. I want compensation."
- **Evidence:** shipment `delivered_at` 2017-12-29 20:19, hẹn 2017-12-13, tức trễ 16 ngày lịch (order ghi giao 2017-12-28, trễ 15 ngày, nên có `data_conflicts` như case 021). Số "18 ngày" của khách không khớp cả hai nguồn. Hãng nhận hàng lúc 2017-11-30 21:52:37, còn `shipping_limit_date` muộn nhất của item là 2017-11-30 13:16:46.
- **Kết luận:** `late_delivery_seller`, hoàn phí ship 92,51 BRL, confidence 0,87, `data_conflicts` chọn nguồn shipment.
- **Phần đã rõ:** tài liệu của bài (`docs/GUIDE.md`, bản cập nhật Day 24) quy định lỗi seller/hãng vận chuyển được xét bằng **thời điểm** `handed_to_carrier_at` so với `shipping_limit_date` muộn nhất, tính cả giờ, còn việc đơn có trễ hay không mới tính theo ngày lịch. Bàn giao 21:52 sau hạn 13:16 cùng ngày là muộn 8 giờ 36 phút, nên là lỗi seller. Code của tôi so timestamp đúng như vậy; nhánh này cũng áp cho các case 020 và 046 (bàn giao muộn hơn hạn trong cùng ngày lịch).
- **Phần tôi vẫn không chắc:** lời khách nói 18 ngày nhưng evidence cho 16 (hoặc 15 theo order). Tôi coi lời khách đúng hướng (có trễ) nhưng sai số, và vẫn kết luận trễ, vì mọi số tiền (phí ship 92,51 BRL) lấy từ evidence chứ không từ lời khách. Tôi chưa có `claim_assessments` để ghi rằng con số 18 ngày là `partially_supported`; scorer có thể kỳ vọng thông tin đó. Confidence 0,87 là ước lượng thủ công (0,92 trừ 0,05 vì có xung đột nguồn), chưa hiệu chỉnh. Cách sửa: thêm `claim_assessments` cho số ngày trễ khách nêu và so sánh với số ngày trễ theo shipment.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | 100 case chia gần đều: 9 case mỗi loại trong 11 loại vấn đề (riêng `canceled_order_paid` có 10). Phân bố đều và sạch như vậy không tồn tại trong dữ liệu vận hành thật: việc luật của tôi chia ra đúng 9 case mỗi loại cho thấy luật khớp với cách sinh dữ liệu, không nói gì về tần suất thật của từng loại. Duplicate capture luôn trùng `authorization_id` và số tiền: luật so khớp chính xác sẽ bỏ sót một lần trừ trùng có số tiền lệch vài centavo. |
| Lời khiếu nại sinh từ mẫu câu | Câu khách chỉ là một số ít mẫu tiếng Anh; vì vậy `claim_hint` bằng regex đủ dùng, và tôi cố ý không để lời khách quyết định kết luận. Khi gặp tin nhắn thật, đa ngôn ngữ, mơ hồ hoặc nhắc nhiều đơn (ở đây mọi case chỉ có `referenced_order_ids` dài 1), bộ luật này sẽ cần LLM đọc lời khách; tôi chưa kiểm chứng điều đó. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập và đồng đều theo từng lời gọi, không có lỗi theo cụm (cả hệ thống sập một đoạn), không có độ trễ đuôi dài. Vì vậy công thức p + p² và p³ cho kết quả sát số đo ở `fault=0.2`; với hệ thật, lỗi tương quan theo thời gian sẽ làm 3 lần retry liên tiếp cùng hỏng thường xuyên hơn mức này. Mỗi điều kiện chỉ chạy một lần, nên số đo `retries=33` ở `fault=0.05` lệch dự đoán 22 (xem mục 0) là nhiễu mẫu. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không có đáp án; `day24 validate` chỉ kiểm schema và trace chứ không kiểm đúng nghiệp vụ. Những chỗ tôi không chắc (số ngày trễ khách nêu lệch evidence mà tôi không ghi `claim_assessments`, `party_type` của `canceled_order_paid` là `platform`, entity của dòng hoàn tiền thanh toán) có thể bị chấm sai mà tôi không biết. Confidence 0,87–0,93 tôi đặt là ước lượng thủ công, chưa hiệu chỉnh bằng dữ liệu. |

## 5. Ghi nhận hỗ trợ

AI đã dùng: Claude Code (mô hình Claude Sonnet 5.5, chạy trong VS Code) được dùng để đọc đề, dò dữ liệu 100 case qua MCP, viết `src/student_agent/workflow.py`, `ARCHITECTURE.md` và bản nháp báo cáo này; tôi duyệt lại các kết quả đo và chịu trách nhiệm về nội dung nộp. Các số đo trong báo cáo lấy từ `results/runs.csv`, log audit của server (`mock-data/audit.jsonl`, chỉ dùng để giải thích số lỗi 503, không đọc trong code) và output của `day24 simulate`. Tài liệu đã đọc: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`, `contracts/`. Người đã trao đổi: không.

## 6. Bonus (nếu làm)

Không làm bài nâng cao (MCP Apps, AG-UI) trong lần nộp này.
