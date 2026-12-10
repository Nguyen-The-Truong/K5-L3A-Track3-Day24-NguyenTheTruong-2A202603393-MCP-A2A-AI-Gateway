# Architecture Record · Day 26 · Track 3

Tài liệu mô tả thiết kế của `src/student_agent/workflow.py`. Mọi tên hàm, mã quyết định và bảng quyền dưới đây khớp với code.

## 1. System overview

```text
inputs/<case_id>.json
        │
        ▼
 Coordinator (solve_case) ── đọc lời khách → `claim_hint` (chỉ để lập kế hoạch, không phải evidence)
        │ task_assigned
        ├──────────► order-agent ──────► get_order, get_order_items
        ├──────────► payment-agent ────► get_payments
        ├──────────► shipment-agent ───► get_shipment
        ├──────────► refund-agent ─────► get_refunds
        ├──────────► policy-agent ─────► get_policy(topic)
        │                 │  mỗi lời gọi đi qua ScopedGateway → ResilientGateway → MCP server
        │ handoff (Finding + decision_code) ◄───────┘
        ▼
 Coordinator áp luật nghiệp vụ (nội dung get_policy) → output nháp
        │
        ▼
 Verifier (không gọi tool) ── PASS, hoặc downgrade về insufficient_evidence
        │
        ▼
 outputs/<case_id>.json  +  traces/trace.jsonl
```

Kế hoạch gọi agent do coordinator quyết định theo **trạng thái đơn trong evidence**, không theo lời khách:

| Điều kiện (từ evidence) | Agent được giao, theo thứ tự |
| --- | --- |
| `get_order` trả `found=false` | dừng ngay: `insufficient_evidence`, trích dẫn chính ref `found=false` |
| `order_status` là `canceled` hoặc `unavailable` | refund-agent; nếu không có bản ghi hoàn tiền thì payment-agent rồi policy-agent (`refund`); nếu có thì policy-agent (`refund_sla`) |
| đơn đã giao | payment-agent; nếu thanh toán sạch thì shipment-agent rồi policy-agent (`late_delivery`, thêm `data_sources` khi hai nguồn lệch nhau) |

Lời khách chỉ làm `claim_hint`, ghi vào `attributes` của `verification_completed`. Không có nhánh nào đổi `primary_issue` chỉ vì lời khách nói vậy. Ví dụ "arrived more than a week late" mà shipment giao đúng hạn thì kết luận là `unsupported_claim`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (đã có `case_id`, `referenced_order_ids`, `customer_message`) | không gọi tool; lập kế hoạch, giao việc, áp luật từ policy, ghép output | `task_assigned` cho từng agent; output nháp gửi verifier |
| Order/item (`order-agent`) | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại, trạng thái, item, seller | `handoff` `ORDER_FOUND` hoặc `ORDER_NOT_FOUND` |
| Payment (`payment-agent`) | `order_id`, danh sách item | `get_payments`: chỉ tính capture `status=captured`; so tổng capture với tiền hàng + phí ship; nhận diện trùng (cùng `authorization_id` và số tiền), thu thừa, trả nhiều phần hợp lệ | `handoff` `PAYMENT_DUPLICATE_CHARGE` / `PAYMENT_PAYMENT_MISMATCH` / `PAYMENT_VALID_SPLIT_PAYMENT` / `PAYMENT_CLEAN` |
| Shipment (`shipment-agent`) | `order_id`, order, item | `get_shipment`: số ngày trễ theo ngày lịch (`delivered_at` so với `estimated_delivery_date`), bên chịu trách nhiệm (giờ bàn giao so với `shipping_limit_date` lớn nhất của các item), phát hiện lệch giữa order và shipment | `handoff` `LATE` / `ON_TIME` / `SHIPMENT_NOT_FOUND` |
| Refund (`refund-agent`) | `order_id`, `received_at` | `get_refunds`: `failed` / `pending` / không có; pending quá hạn SLA hay chưa | `handoff` `REFUND_FAILED` / `REFUND_PENDING` / `REFUND_NONE` |
| Policy (`policy-agent`) | `topic` | `get_policy`; ghi `policy_decided` | `handoff` `POLICY_<TOPIC>_FOUND` hoặc `POLICY_UNAVAILABLE` |
| Verifier | output nháp, ledger evidence của case | không gọi tool; kiểm bất biến (mục 6) | `verification_completed`: `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool được **cưỡng chế bằng code** (`PERMISSIONS` và `ScopedGateway._guard` trong `workflow.py`), không chỉ là quy ước. Agent gọi tool ngoài danh sách sẽ bị `PermissionError`:

| Actor | Tool được phép |
| --- | --- |
| order-agent | `get_order`, `get_order_items` |
| payment-agent | `get_payments` |
| shipment-agent | `get_shipment` |
| refund-agent | `get_refunds` |
| policy-agent | `get_policy` |
| coordinator, verifier | không có |

`get_seller`, `get_customer`, `get_product` không dùng: `seller_id` và `carrier_id` đã có trong item và shipment, nên không gọi thêm.

## 3. Giao tiếp giữa các agent

- **Message envelope.** Agent không gọi nhau. Coordinator giao việc bằng `task_assigned` (`target` là agent, `decision_code` là loại việc, ví dụ `CHECK_PAYMENTS`). Agent trả một `Finding` (dict) cho coordinator và ghi `handoff` với `decision_code` mô tả kết quả. Dữ liệu khách hàng và lập luận không đi vào trace.
- **Correlation.** Mọi event, mọi lời gọi MCP đều mang `case_id`. `ScopedGateway` được tạo mới cho từng case và dùng chung `CaseState`; `ResilientGateway` đưa `case_id` vào idempotency key nên evidence không dùng chéo case.
- **Điều kiện handoff.** Agent chỉ handoff sau khi nhận đủ evidence cần thiết (mọi `call` đã thành công). Nếu một nguồn bắt buộc hỏng thì `GatewayError` nổi lên, agent không handoff và CLI ghi fallback cho case.
- **Timeout và vòng lặp.** Timeout và retry do `ResilientGateway` giữ (`call_timeout` 60 giây, tối đa 3 lần). Luồng là một đường thẳng, mỗi agent được giao tối đa một lần cho mỗi case, không có agent nào giao việc lại cho agent khác, nên không có vòng lặp.

## 4. Evidence lifecycle

1. `ScopedGateway.call/try_call` gọi `ResilientGateway`, rồi nhận evidence đã được `mcp_gateway` kiểm theo schema `day26-mcp-evidence-v1`. Response sai contract bị `GatewayError(invalid_response)` và không bao giờ vào agent.
2. Ngay khi nhận, `_consume` lưu `evidence_ref` vào `CaseState.refs` (khoá là tên tool, hoặc `policy:<topic>`) và `CaseState.received`, rồi emit `tool_result_consumed` với `tool_name` và `evidence_refs=[ref]`. Nhờ vậy mọi ref trong output đều có event tương ứng.
3. Khi ghép output, coordinator chỉ trích dẫn evidence **nâng đỡ kết luận** (hàm `cite(...)`). Evidence đã tiêu thụ nhưng không liên quan thì không được trích. Ví dụ `duplicate_charge` trích order, item, payments, policy `payments`; không trích shipment. Bảng trích dẫn theo loại vấn đề:

   | `primary_issue` | Evidence được trích |
   | --- | --- |
   | `insufficient_evidence` | `get_order` (`found=false`) |
   | `canceled_order_paid` | order, payments, policy `refund` |
   | `unavailable_order_paid` | order, items, payments, policy `refund` |
   | `refund_pending`, `refund_failed` | order, refunds, policy `refund_sla` |
   | `duplicate_charge`, `payment_mismatch`, `valid_split_payment` | order, items, payments, policy `payments` |
   | `late_delivery_*` | order, items, shipment, policy `late_delivery` (+ `data_sources` khi có xung đột) |
   | `unsupported_claim` | order, shipment, policy `late_delivery` (+ `data_sources` khi có xung đột) |

4. Verifier kiểm mọi ref trong output đều thuộc `CaseState.received` của chính case đó. Cache của gateway bị xoá sau mỗi case (`forget_case`), nên evidence không sống sang case khác.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Nguồn bắt buộc (order, items, payments, shipment, refunds) hết retry thì `GatewayError(transient)` nổi lên, CLI ghi `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Policy lỗi sau retry | Có (như trên) | `get_policy` đi qua `try_call`: agent vẫn kết luận bằng luật đã biết nhưng hạ confidence xuống tối đa 0,6 (hoặc trừ 0,3), không bịa nội dung policy | `handoff`, `POLICY_UNAVAILABLE` |
| Not found | Không: cache âm theo idempotency key | `get_order` `found=false` là evidence: output `insufficient_evidence`, confidence 0,25, hoàn 0 BRL | `handoff`, `ORDER_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Bài này không dùng LLM: coordinator đọc lời khách bằng luật (`claim_hint`), nên không có đường lỗi LLM | không áp dụng |
| Source conflict | Không (không phải lỗi tạm thời) | Hỏi `get_policy(data_sources)`: tin carrier tracking (shipment) hơn bản ghi order. Ghi `data_conflicts` với `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`. Nếu không lấy được policy thì `selected_source=null`, và khi lệch này ảnh hưởng tới kết luận trễ thì hạ xuống `insufficient_evidence` | `policy_decided`, `POLICY_DATA_SOURCES_APPLIED` |
| Invalid specialist result | Không | Verifier bắt (tổng tiền lệch, ref lạ, hoàn quá số đã thu...) thì **hạ cấp**: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0, hành động `ESCALATE_TO_MANUAL_REVIEW`; không "sửa cho đẹp" | `verification_completed`, `DOWNGRADED_<mã>` |

Kiểm thử offline: `day26 simulate` và `pytest` (xem `docs/resilience.md`).

Retry có giới hạn và idempotent. Thiếu evidence không bao giờ được chuyển thành dữ liệu phỏng đoán.

## 6. Verification invariants

Hàm `verify_output` (thuần, không gọi tool) kiểm trước khi chốt. Mỗi mục sai là một mã dùng trong `DOWNGRADED_<mã>`:

| Mã | Bất biến |
| --- | --- |
| `REFUND_TOTAL_MISMATCH` | tổng `refund_lines[].amount_brl` bằng `recommended_refund_brl` (làm tròn 2 chữ số) |
| `NO_ACTION_WITH_REFUND` | `no_action` thì không có tiền hoàn |
| `ACTION_REQUIRED_WITHOUT_ACTION` | `action_required` thì có ít nhất một `resolution_actions` |
| `FOREIGN_EVIDENCE_REF` | mọi `evidence_ref` trích dẫn là ref thật nhận từ gateway **trong case này** |
| `CONFIDENCE_OUT_OF_RANGE` | confidence thuộc [0, 1] |
| `INSUFFICIENT_EVIDENCE_OVERCONFIDENT` | `insufficient_evidence` đi với confidence ≤ 0,3 và hoàn 0 |
| `ENTITY_OUT_OF_SCOPE` | `affected_entities.order_ids` nằm trong `referenced_order_ids` của case |
| `REFUND_EXCEEDS_CAPTURED` | số tiền hoàn không vượt tổng đã thu (với `refund_failed`: không vượt số tiền của bản ghi hoàn) |

Schema được `day26 run` kiểm sau đó (`contracts.validate_output`); responsibility/action thống nhất vì cả hai được sinh từ cùng một nhánh luật.

## 7. Reproducibility

- Không dùng LLM, không dùng số ngẫu nhiên trong `solve_case`: cùng dữ liệu thì cùng output (chỉ `evidence_ref` và `event_id` do server/trace sinh nên khác nhau giữa các lần chạy).
- Concurrency: xử lý tuần tự từng case, một lời gọi MCP tại một thời điểm (`cli.py`).
- Dependency: `pip install -e ".[dev]"` theo `pyproject.toml` (Python 3.12 khi làm bài; yêu cầu tối thiểu 3.11). `mcp>=2`, `httpx2>=2`.
- Lệnh chạy: `day26 mock-server [--fault-rate F]`, rồi `day26 run --note "..."`, `day26 validate`, `day26 package`, `day26 verify --mssv 2A202603393`.
- Dữ liệu: Olist (Kaggle) + `day26-cases-v2.zip`, dựng bằng `day26 build-world`.
- Tài nguyên: 100 case chạy khoảng 20 giây với server local; không cần GPU. `.env` chỉ chứa `MCP_API_KEY` và không được commit.
