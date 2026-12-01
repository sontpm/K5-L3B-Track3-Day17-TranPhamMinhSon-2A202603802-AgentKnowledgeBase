# Báo cáo Lab Day 17 — Agent Knowledge Base

**Họ tên:** Trần Phạm Minh Sơn · **MSSV:** 2A202603802 · **Provider / model:** `LLM_PROVIDER=openai`, `MODEL_STRONG=openai/gpt-6-luna`, `MODEL_FAST=openai/gpt-6-luna` (đơn giá cấu hình trong `.env`: \$0.10 / \$0.50 mỗi 1M token in / out).

## 0. Đọc repo (mục 0.1)

1. **Tính công bằng của benchmark & cộng dồn token đa luồng:** Trong [kb/llm.py](kb/llm.py), cả 6 hệ thống gọi chung `llm.chat()` (cùng model, `max_tokens`) và cùng `flat_rag.generate()` với `ANSWER_SYSTEM`, chỉ khác phần *context* đưa vào. Cache theo hash nội dung trong `out/cache/llm_cache.jsonl` phát lại `sec` gốc khi cache hit nên thời gian đo vẫn nhất quán. Mỗi thread dùng `threading.local()` (`Usage`); `imap()`/`pmap()` thu hồi `child = reset_usage()` sau mỗi tác vụ và cộng qua `_merge()` dưới `_lock` về `parent`.
2. **Metadata của `data/raw/`:** Mỗi trang do [kb/crawl.py](kb/crawl.py) phân tích gồm `url`, `title`, `section`, `prev`, `next`, `links`, `symbols`, `slug`, `markdown`. `prev`/`next` và `links` dùng cho `follow_links` (Part 3) và cạnh `NEXT`, `LINKS_TO` (Part 5); `symbols` dùng để thống kê API (Part 1) và tạo node `Symbol`/`Object` cùng cạnh `MENTIONS`, `MEMBER_OF` (Part 5); `section` dùng lọc cặp gần trùng khác section (Part 4) và cạnh `IN_SECTION` (Part 5).
3. **Các loại câu hỏi trong `data/questions.json`:** 25 câu gồm 6 nhóm: `single_hop` (13), `multi_hop` (4), `cross_component` (3), `aggregation` (2), `unanswerable` (2), `conflict` (1). Dự đoán ban đầu: `flat` RAG dễ thua ở `multi_hop`, `cross_component`, `conflict` (vì top-k dễ chọn một phía) và `aggregation`.

## 1. Khám phá corpus

| Section | Số trang | Section | Số trang |
|---|---:|---|---:|
| `timeline-js` | 24 | `best-practices` | 7 |
| `timeline-react` | 21 | `integrations` | 6 |
| `examples` | 13 | `about` | 5 |
| `features` | 12 | `graph-nexus` | 3 |
| `installing` | 10 | `site` | 1 |
| `basics` | 8 | **Tổng** | **110** |

- **Trang dài nhất / ngắn nhất:** `graph-nexus-timeline-js-api` (41.246 ký tự) / `examples-teammessages` (105 ký tự).
- **Số cặp gần trùng (Jaccard shingle 5 từ ≥ 0,5, khác section):** **16 cặp**, đều là cặp `graph-nexus-timeline-react-*` ↔ `graph-nexus-timeline-js-*`.
- **Top symbol xuất hiện nhiều trang nhất:** `Chart.load` (12), `Chart.layout` (10), `Chart.foreground` (8), `Chart.expand` (6), `Graph.neighbours` (6).
- **Nhận xét:** Corpus có 16 cặp trang gần như trùng lặp giữa bản React và JS khiến top-k chunk dễ bị chiếm chỗ bởi bản sao. Nhiều kiến thức quan trọng nằm rải rác trên nhiều trang (vd `combos` + `map mode` ở `q09`, `3D view` + `map mode` ở `q10`, chính sách deprecation + tần suất major release ở `q18`) hoặc mâu thuẫn trực tiếp (`pdf-export` vs `about-security` / `third-party-libraries` ở `q11`). Ngoài ra các trang API dài 19k–41k ký tự vượt xa cửa sổ một chunk.

## 2. Chunking, BM25, flat RAG

| Câu hỏi | Gold page(s) | `fixed` top-6 có đủ gold? | `heading` top-6 có đủ gold? |
|---|---|---|---|
| `q01` (single_hop) | `graph-nexus-integrations-webgl` | 1.00 | 1.00 |
| `q04` (single_hop) | `combos`, `layout-basics` | 1.00 | 1.00 |
| `q09` (cross_component) | `map-mode`, `combos` | 0.50 | 0.50 |
| `q10` (cross_component) | `3d-view`, `map-mode` | 0.50 | 0.50 |
| `q11` (conflict) | `pdf-export`, `about-security`, `third-party-libraries` | 0.67 | **1.00** |
| `q18` (multi_hop) | `deprecation-process`, `upgrading` | 0.50 | 0.50 |
| `q23` (multi_hop) | `performance`, `combos`, `layout-basics` | 1.00 | 1.00 |
| **Trung bình 23 câu có gold** | — | **0.920** | **0.935** |

- **Vai trò breadcrumb và tokenizer tách `camelCase`:** Breadcrumb (`Title > H2 > H3`) gắn lại ngữ cảnh phân cấp vào từng section ngắn nên các đoạn như `## Dependencies` vẫn mang theo từ khóa `"PDF Export"` để khớp truy vấn `q11` (nâng recall `q11` từ 0.67 lên 1.00). Tokenizer tách `GraphNexus.webGLSupport` thành `graphnexus`, `webglsupport`, `web`, `gl`, `support` giúp BM25 bắt được cả tên API chính xác lẫn câu hỏi ngôn ngữ tự nhiên.

## 3. Agentic loop

| Câu | Số bước | Chuỗi hành động | Dừng vì |
|---|---|---|---|
| `q01` (dừng bước 1) | 1 | `answer()[+0]` | Judge đánh giá `sufficient=True` ngay từ search đầu |
| `q07` (đa bước + `open_page`) | 4 | `search(Graph Centrality...) [+3]` → `search(Graph.betweenness...) [+2]` → `open_page(graph-nexus-features-graph-centrality) [+1]` → `answer()[+0]` | `sufficient=True` sau khi đọc toàn trang (`score` tăng từ `0.5` ở `flat` lên `1.0`) |
| `q24` (unanswerable) | 3 | `search(Nexus commercial license...) [+1]` → `search(Graph Nexus commercial...) [+1]` → `search(Graph Nexus... price) [+0]` | Bị kẹt (`added=0`), `sufficient=False` → từ chối đúng |

*(Lưu ý: qua toàn bộ 25 câu, fast judge chủ yếu dùng `search` và `open_page` chứ chưa kích hoạt `follow_links` do kết quả search ban đầu đã bám sát thực thể.)*
- **Chi phí so với flat:** `agentic` tốn trung bình **2,4 lần gọi LLM** và **2.152 in / 226 out token** (\$0,0003/câu) so với `flat` **1,0 lần gọi** và **999 in / 97 out token** (\$0,0001/câu) — gấp ~2,2× token và ~2,7× độ trễ (`9,21s` vs `3,46s`).

## 4. Compiled wiki

- **Dòng `CONFLICT:` trích từ `data/wiki/export.md` và đối chiếu trang gốc:**
  > `CONFLICT: The PDF writer is built into Nexus and requires no extra dependency, import, or script tag [graph-nexus-features-pdf-export] vs PDF export uses PDFKit and can also use SVG-to-PDFKit [graph-nexus-integrations-third-party-libraries].`
  (Ngoài ra `dependencies-security.md` còn ghi nhận đối lập tương tự với `[graph-nexus-about-security]`, và `_lint.md` phát hiện tổng cộng **12** dòng mâu thuẫn.)
  - **Kiểm chứng trên trang gốc:** `data/raw/graph-nexus-features-pdf-export.md` mục `## Dependencies` viết *"None. The PDF writer is built into Nexus, so there is nothing extra to install, import or load with a script tag."*; trong khi `graph-nexus-about-security.md` (*"Using PDF chart export requires importing PDFKit and optionally SVG-to-PDFKit..."*) và `graph-nexus-integrations-third-party-libraries.md` khẳng định phải dùng PDFKit.
- **Chi phí index wiki (`out/index_costs.json`):** **132** lời gọi (110 enrich + 22 compile), **204.572** token vào / **80.909** token ra, `824,5s` LLM time, **\$0,0609**.

## 5. Knowledge graph

Tổng cộng **561 node** và **1.815 cạnh** (`deterministic`: 1.242, `derived`: 434, `llm`: 139).

| Node / Quan hệ chính | Số lượng | Lớp |
|---|---:|---|
| Node: `Symbol` (266), `Page` (110), `Feature` (43), `Value` (32), `Option` (26), `Component` (26), `Mode` (12), `Section` (11), `Object` (11), `Method` (10), `Library` (10), `Event` (4) | 561 | `deterministic` + `llm` |
| `MENTIONS` (434), `LINKS_TO` (347), `MEMBER_OF` (256), `IN_SECTION` (110), `NEXT` (95) | 1.242 | `deterministic` |
| `RELATED` (222), `MENTIONED_IN` (212) | 434 | `derived` |
| `CONFIGURED_BY` (42), `REQUIRES` (36), `PART_OF` (32), `DEFAULT_IS` (17), `IGNORES` (5), `ALTERNATIVE_TO` (5), `INCOMPATIBLE_WITH` (1), `REPLACED_BY` (1) | 139 | `llm` |

- **Tỉ lệ triple bị loại:** sai ontology **0,0%** (`0/139`), sai evidence **0,0%** (`0/139`) — toàn bộ 139 triple raw do `gpt-6-luna` sinh ra đều đúng ontology và có trích dẫn khớp nguyên văn.
- **3 triple hữu ích nhất:**
  1. `PDF export -[REQUIRES]-> PDFKit` `[graph-nexus-about-security]` ("Using PDF chart export requires importing PDFKit...")
  2. `Alpha features -[INCOMPATIBLE_WITH]-> production` `[graph-nexus-about-alpha-beta-features]` ("you should not deploy them to production")
  3. `chart.export -[IGNORES]-> selection highlights and on-canvas overlays` `[graph-nexus-features-pdf-export]`
- **1 triple sai/nhiễu lọt qua bộ lọc:** `3D view -[PART_OF]-> Analyse` `[examples-suppliernetwork]` với evidence `"## Analyse \n\n Size by betweenness Group by country Merge parallel lanes 3D view"`. Lý do lọt: `evidence_ok` chỉ kiểm tra chuỗi con / ≥70% từ xuất hiện trong trang nên câu liệt kê các nút giao diện trên thanh công cụ của một bài demo vẫn qua lọc dù `Analyse` không phải thành phần kiến trúc SDK.

## 6. GraphRAG

- **`q11` trong GraphRAG vs `flat` top-6:** Subgraph `q11` (`HUB_DEGREE=40`) có **68 node / 138 cạnh**. 6 trang `textualize` chọn gồm `graph-nexus-features-pdf-export`, `graph-nexus-integrations-third-party-libraries`, `graph-nexus-installing-using-graph-nexus-with-plain-javascript`, `graph-nexus`, `graph-nexus-timeline-react-timeline-basics`, `graph-nexus-basics-architecture` (gần tương đồng top-6 của `flat`, trừ việc thiếu `graph-nexus-about-security`). Tuy vậy `graph` và `hybrid` vẫn chỉ đạt **0,5** trên `q11` vì `textualize()` chỉ lấy **1 chunk BM25 cao nhất mỗi trang**: trên trang `pdf-export`, chunk `#0` (`PDF Export > Introduction`, điểm `12,501`) thắng chunk `#1` (`PDF Export > Dependencies`, điểm `12,196` chứa `"None..."`), nên generator chỉ thấy tuyên bố dùng PDFKit.
- **Khi bỏ hub cut-off (`HUB_DEGREE` → ∞):** Subgraph `q11` phình từ **68 node / 138 cạnh** lên **180 node / 361 cạnh** (~2,6×). Dù kéo thêm được `graph-nexus-about-security` vào ngữ cảnh, trang `pdf-export` vẫn chỉ gắn chunk `#0` nên câu trả lời vẫn chọn PDFKit (`0,5`).

## 7. Benchmark

| system | accuracy | gold-page recall | latency (s) | LLM calls | tokens in / out | cost / q (USD) | errors |
|---|---|---|---|---|---|---|---|
| closed_book | 12% | 0% | 8.48 | 1.0 | 51 / 472 | 0.0002 | 0 |
| flat | 86% | 93% | 3.46 | 1.0 | 999 / 97 | 0.0001 | 0 |
| agentic | 88% | 92% | 9.21 | 2.4 | 2152 / 226 | 0.0003 | 0 |
| wiki | 70% | 98% | 3.98 | 1.0 | 2335 / 108 | 0.0003 | 0 |
| graph | 84% | 80% | 3.50 | 1.0 | 1998 / 98 | 0.0002 | 0 |
| hybrid | 84% | 98% | 4.09 | 1.0 | 2158 / 108 | 0.0003 | 0 |

Theo loại câu: `single_hop` (n=13): `flat`/`agentic` 96% > `graph`/`hybrid` 85% > `wiki` 77%; `multi_hop` (n=4): `flat`/`agentic`/`wiki`/`hybrid` 88% > `graph` 75%; `cross_component` (n=3): `flat`/`agentic`/`graph` 83% > `wiki`/`hybrid` 67%; `aggregation` (n=2): `agentic`/`graph`/`hybrid` 100% > `flat` 75% > `wiki` 0%; `conflict` (n=1): **`wiki` 100%** > các hệ khác 50%; `unanswerable` (n=2): **`graph`/`hybrid` 100%** > các hệ khác 50%.

1. **Hệ thống thắng theo loại câu:** `flat`/`agentic` mạnh nhất ở `single_hop` (96%) vì trích nguyên văn chunk; `agentic` thắng `flat` ở `q07` (`aggregation`: 100% vs 50%) nhờ đọc trọn trang `graph-centrality`; **`wiki` là hệ thống duy nhất thắng `conflict` (`q11`: 1,0)** nhờ bước biên dịch tổng hợp đã đặt hai trang đối lập cạnh nhau bằng dòng `CONFLICT:`; `graph`/`hybrid` thắng tuyệt đối ở `unanswerable` (100%: từ chối đúng cả `q24` và `q25`, trong khi `flat`/`agentic`/`wiki` bị nhiễu bởi chunk cài đặt chung trên `q25`) nhưng `graph` mất điểm ở `q03` (0,0) do chỉ giữ 1 chunk/trang.
2. **Recall vs Accuracy:** Recall cao chưa đảm bảo trả lời đúng. Các trường hợp `recall = 1,0` nhưng `score < 1,0`: `flat` trên `q07` (0,5 — thiếu ý `betweenness`) và `q11` (0,5 — thiếu chunk `#1`), `graph`/`hybrid` trên `q03` (0,0 — đúng trang `layout-basics` nhưng chọn nhầm chunk thay vì đoạn nói về `organic`), và `wiki` trên `q07`/`q09`/`q15`/`q21` (0,0 — trang wiki có trích nguồn `[slug]` gốc nhưng chi tiết cụ thể như `1500 world units` hay danh sách 17 ngôn ngữ đã bị lược bỏ lúc tóm tắt).
3. **Điểm hoà vốn (theo giá `.env` 0,1 / 0,5 USD/1M token):** Chi phí index một lần: `wiki` = \$0,0609 (285.481 token), `graph` = \$0,0809 (255.248 token). So với `flat` (\$0,00015/câu, 1.095 token/câu), cả `wiki` (\$0,00029/câu, 2.443 token) và `graph` (\$0,00025/câu, 2.096 token) đều tốn nhiều token hơn trên mỗi câu hỏi → **không bao giờ hoà vốn so với `flat`**. Nếu so với `agentic` (\$0,00033/câu, 2.378 token/câu), `wiki` hoà vốn sau **1.436 câu** (chỉ tính USD; tổng token/câu vẫn cao hơn 64,5 token), còn `graph` hoà vốn sau **1.001 câu** về USD (hoặc **905 câu** về tổng token).
4. **Kiểm tra tay 5 câu & thiên lệch judge:** Kiểm tra 5 mẫu đa dạng (`flat/q11`, `graph/q11`, `agentic/q25`, `wiki/q06`, `hybrid/q18`): **đồng ý 5/5 (100%)**. Tuy nhiên ở `q12`, judge khá khắt khe khi chấm 0,5 cho mọi hệ thống chỉ vì thiếu gợi ý "export SVG" dù câu hỏi chỉ hỏi về font và ký tự tiếng Trung/Ả Rập. Vì judge dùng chính `gpt-6-luna` (cùng model với generator), kết quả có nguy cơ mắc *self-preference bias* (ưu tiên văn phong của chính model, Panickssery et al. 2024) và *verbosity bias* (Zheng et al. 2023).
5. **Ý nghĩa thống kê (Bootstrap 95% CI, 1.000 lần lấy mẫu lại, seed=42):** Với n=25, hiệu `flat − closed_book` = `+74,0` pp (CI `[+62,0, +86,0]`) và `wiki − flat` = `−16,0` pp (CI `[−30,0, −4,0]`) khác 0 có ý nghĩa; mọi cặp còn lại đều chứa 0 (`agentic − flat`: `+2,0` pp, CI `[0,0, +6,0]`; `graph − flat`: `−2,0` pp, CI `[−18,0, +12,0]`; `hybrid − flat`: `−2,0` pp, CI `[−14,0, +10,0]`).

**Giới hạn:** Cỡ mẫu nhỏ (25 câu, riêng `conflict` chỉ có 1 câu, `aggregation`/`unanswerable` có 2 câu), mỗi cấu hình chạy 1 lần, đơn giá token trong `.env` mang tính tham chiếu (0,1/0,5), và judge cùng model với generator.

## 8. Khuyến nghị

> *"Với một bộ tài liệu SDK thật của công ty, tôi sẽ chọn `flat` RAG (heading chunk + BM25 tách camelCase) làm mặc định và kết hợp `agentic` loop khi truy vấn đa bước, kèm một lượt `compile_wiki` định kỳ chỉ để phát hiện mâu thuẫn tài liệu (`_lint.md`), vì với 86% accuracy ở mức chi phí thấp nhất (\$0,00015/câu, 3,46s, không tốn phí index), `flat` đã tiệm cận `agentic` (88%) và vượt `wiki` (70%) tới 16 điểm phần trăm; trong khi `graph`/`hybrid` (84%) không thắng được `flat` trên bài toán SDK nhỏ để bù được chi phí dựng đồ thị (\$0,0809, 1.219s LLM)."*

## Bonus — Global Summaries & Phân tích nhóm Graph

- **Global Summaries (`kb/global_rag.py`):** Gom đồ thị ngữ nghĩa thành **20 cộng đồng Louvain** và tóm tắt bằng fast model (20 calls, 15.867 in / 7.079 out token, **\$0,0051**). Chạy Map-Reduce trên 2 câu `aggregation`: đạt **1,0** ở `q07` (tổng hợp khái niệm các phép đo centrality theo hướng link, 21 calls, `21,79s`) nhưng **0,0** ở `q21` (yêu cầu liệt kê cụ thể ≥5 ngôn ngữ không được WebGL hỗ trợ, 21 calls, `20,25s`), vì tóm tắt cộng đồng nén bớt các danh sách liệt kê chi tiết. Trung bình `aggregation` = **50%** (so với `flat` 75%, local `graph` 100%).
- **Nhóm `multi_hop + cross_component + conflict` (8 câu: `q06, q09, q10, q11, q14, q17, q18, q23`):** `flat` = **81,2%**, `agentic` = **81,2%**, `wiki` = **81,2%**, `graph` = **75,0%**, `hybrid` = **75,0%** (`graph − flat = −6,2` pp; không đạt ngưỡng +15 pp). Nguyên nhân chính là với corpus 110 trang SDK giàu từ khóa định danh API, BM25 theo heading đã đạt recall rất cao nên lợi thế mở rộng đồ thị không bù lại được việc `textualize` chỉ lấy 1 chunk/trang.
