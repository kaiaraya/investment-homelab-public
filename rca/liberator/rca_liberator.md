# Cumulative Root Cause Analysis (RCA) & Edge Case Knowledge Base: Liberator Securities (WebTrade)
**Broker Platform:** `LIBERATOR` (Liberator WebTrade Portal)  
**Main URL:** `https://webtrade.liberator.co.th`  
**Target Accounts:** Cash Balance (`<liberator-acct>` / `<REDACTED_LIBERATOR_USERNAME> C`)  
**Last Updated:** 2026-11-26  
**Lifecycle Methodology:** PDCA (Plan - Do - Check - Act) Continuous Annealing  

---

## 🧭 วัตถุประสงค์ของเอกสาร (Purpose & PDCA Policy)
เอกสารนี้ทำหน้าที่เป็น **Single Source of Truth (SSOT)** สำหรับองค์ความรู้เฉพาะทางของ **Liberator WebTrade** เพื่อ:
1. บันทึก Root Cause, Edge Cases, และวิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Verified Solutions) จากการทดสอบจริง
2. ป้องกันไม่ให้ Agent หรือ Developer ต้องแก้ปัญหาเดิมซ้ำ ช่วยประหยัดเวลาและลดความเสี่ยงต่อการถูกล็อกบัญชี
3. ติดตามและกำกับดูแลความปลอดภัยของบัญชีเทรดอย่างเข้มงวดสูงสุด

---

## 📋 สารบัญประวัติเหตุการณ์และการแก้ไข (PDCA Incident Registry)

| วันที่ | รหัสเหตุการณ์ | ปัญหาที่พบ (Symptom) | สาเหตุที่แท้จริง (Root Cause) | สถานะ |
| :--- :---: | :---: | :--- | :--- | :---: |
| 2026-10-03 | `LIB-RCA-001` | ความเสี่ยงบัญชีถูก Lock หากกรอก OTP ผิดเกิน 3 ครั้ง / ระบบเกือบหยิบ OTP เก่ามากรอก | `candidate_payload` ใน `kdeconnect_service` ยอมให้หยิบ SMS ล่าสุดมาใช้แม้ Ref Code ไม่ตรง เมื่อเกิด Network Latency | 🟢 RESOLVED |
| 2026-10-03 | `LIB-RCA-002` | อัตราการยิง Gemini เกินโควตา Free Tier (429 Too Many Requests) ขณะรอ OTP | `extract_otp_from_text` ส่งแจ้งเตือนทุกแอปบนมือถือเข้า LLM แม้ไม่มีคำสำคัญเกี่ยวกับ OTP/ตัวเลข | 🟢 RESOLVED |
| 2026-10-03 | `LIB-RCA-003` | ข้อผิดพลาด `NameError: name 'AuthStatus' is not defined` | ลืม Import Enum `AuthStatus` และ `BrokerPlatform` ในโมดูล `driver.py` | 🟢 RESOLVED |
| 2026-10-03 | `LIB-RCA-004` | ตัวเลขติดลบ (เช่น Unreal P/L) แปลงเป็น float แล้วได้ 0.0 หรือเกิด ValueError | เว็บ Liberator ใช้ Unicode En-Dash (`–` U+2013) แทนเครื่องหมายลบมาตรฐาน (`-` ASCII 45) | 🟢 RESOLVED |
| 2026-10-03 | `LIB-RCA-005` | แถวจากตารางประวัติ Order (#14560) ถูกดึงเข้ามาปนในรายชื่อหุ้น Portfolio | ใช้ selector กวาด `table tr` รวม ทำให้จับแถวจากตารางคำสั่งซื้อขายที่มีโทเค็นคล้ายกัน | 🟢 RESOLVED |
| 2026-10-05 | `LIB-RCA-006` | Startup รายงานว่า Liberator session ใช้งานได้ แต่จริง ๆ JWT หมดอายุ (~24 ชม.) แล้ว → เข้า `/Portfolio` แล้วโดน Redirect ไป `/login` | `verify_saved_session()` ไม่เคย decode/ตรวจ `exp` ของ JWT ในคุกกี้ `api-token` / `ws-token` จึงมอง session ที่ "จำไว้แต่หมดอายุ" ว่าใช้ได้ (ขัด Anti-Mock Guardrail) | 🟢 RESOLVED |
| 2026-10-05 | `LIB-RCA-007` | `scripts/preflight_check.py` รายงาน `✅ Liberator WebTrade: Saved session exists` (และแบบเดียวกันกับ Click2Win) ทั้งที่ JWT ของ session **หมดอายุไปแล้ว ~29 ชม.** → ผู้ใช้/Agent เข้าใจผิดว่าระบบพร้อมใช้ | preflight ตรวจแค่ `os.path.exists(lib_path)` (L120-122) ไม่ได้เรียก `session_token_expiry()` / `verify_saved_session()` ที่ `LIB-RCA-006` แก้ให้ decode `exp` แล้ว → preflight ยัง "เชื่อว่าใช้ได้" ขณะที่ driver บอก "หมดอายุ" (ขัด Zero-Contradiction) | 🟢 **RESOLVED (2026-10-06)** — preflight ใช้ shared inspector (`app.brokers.liberator.session_health` + `app.brokers.krungsri.session_health`) แล้ว; Krungsri เองก็ปิดช่องโหว่เดียวกันใน `KSS-RCA-011` |
| 2026-10-09 | `LIB-RCA-016` | `page.locator("#OrderTableList tbody tr").filter(has_text=re.compile(r"\b11894\b"))` คืน **0 แถว** ทั้งที่มี order #11894 จริงในตาราง ⇒ หาปุ่ม `Change`/`Cancel` ไม่เจอ (`matches=0`, click timeout) | `<tr>` ของ `#OrderTableList` เป็น Vue ที่ `<td>` ติดกันโดยไม่มี text node คั่น → `textContent` = `'1189410:03:21BCHSELL12.004,00004,0000Open Change  Detail  Cancel '` → `\b` หลัง `11894` ไม่มี (ตัวถัดไปคือ `1` ของ `10:03:21`) จึง **ไม่ match เด็ดขาด** | 🟢 RESOLVED — anchor ด้วย checkbox แทน: `#OrderTableList tbody tr:has(input[id='<order_no>'])` |
| 2026-10-09 | `LIB-RCA-017` | ถ้ากรอก `#price` / `#volume` / `#pin` ตรง ๆ ขณะ amend → ค่าไปลง **ฟอร์ม Buy/Sell footer** ไม่ใช่ฟอร์ม amend ในโมดอล | DOM มี id **ซ้ำ 2 ชุด** — footer มาก่อน (ค่า `''`, placeholder `Price ...`), overlay amend มาหลัง (ค่า `'12.00'`) → `page.locator("#price")` = first match = **ตัวผิด** | 🟢 RESOLVED — scope ด้วย `div.overlay` เสมอ (`overlay.locator("#price")`) |
| 2026-10-09 | `LIB-RCA-018` | `cancel_order()` คืน `"Order #NNN does not have an active cancel action (may already be matched)"` ทั้งที่แถวยังมีปุ่ม `Cancel` อยู่ ⇒ **cancel ไม่เคยทำงานเลย** | selector เดิม `button:has-text('Cancel'), [role='button']:has-text('Cancel'), svg.text-sell` — DOM จริงเป็น `<div class="cursor-pointer">Cancel</div>` (ไม่มี `button`/`role`) และ `svg.text-sell` เป็น selector สกุล **Click2Win** (ผิด Broker Knowledge Isolation) | 🟡 CODE FIXED — ใช้ `_order_action_locator(row, "Cancel")`; **ยังไม่ live-test** (ต้องมี order ที่ user ยอมให้ยกเลิก → HITL) |
| 2026-10-15 | `LIB-RCA-019` | `/nego lib` ต่อราคาได้ทั้งที่ **ราคาตั้งต้นอ่านไม่ได้** และ amend ไม่เคยพิสูจน์ว่าแถวที่กำลังกด `Change` เป็นหุ้นตัวที่ตั้งใจ ⇒ เสี่ยงแก้ออเดอร์ผิดตัวบนราคาที่เดาเอง (ขัด Anti-Mock + Broker Safety) | 3 จุดร่วม: (1) `get_market_bid_offer()` คืน `_unknown_quote()` แบบ **เงียบ** (`success` หายไป, `source="unavailable"`) และ `_plan_nego()` เช็คแค่ `source` → envelope ใหม่ที่ `success=False` **หลุดผ่าน** ; (2) `_broker_modify('lib')` ไม่ re-check ราคาก่อน amend (ราคาที่อ่านตอน plan อาจตายไปแล้ว) ; (3) `change_order()` กด `Change` โดยไม่ยืนยัน symbol ของแถวจริง | 🟢 RESOLVED (2026-10-15) — explicit `QUOTE_UNAVAILABLE` envelope + fence fail-closed 2 ชั้น + symbol gate ก่อนกด `Change` + `/nego` halt เป็น batch |
| 2026-10-15 | `LIB-RCA-020` | `/nego lib` อ่าน Bid1/Offer1 จาก depth table บนจอ ซึ่ง **ไม่มีชื่อหุ้นอยู่ในตัว** ⇒ พิสูจน์ไม่ได้ว่า quote เป็นของ symbol ที่ขอ (หลักฐานสด: ขอ `BCH` แต่กระดานยิง `POST /vb/stock/bid-offer {"orderBookId": 65781}` → `n:"A"` / AREEYA) | กระดาน WebTrade key ด้วย **`orderBookId`** ไม่ใช่ symbol text; `<thead>` ของ depth table มีแค่ `Bid`/`Offer`; `/Portfolio` ยัง render symbol เก่าระหว่างคำขอใหม่กำลังมา | 🟢 RESOLVED (2026-10-15) — เปลี่ยนไปอ่านผ่าน API: `GET /vb/config` (map symbol→orderBookId) → `POST /vb/stock/info` → **gate `n == symbol`** ไม่ตรง ⇒ `QUOTE_UNAVAILABLE` + `SYMBOL_MISMATCH`; `source="liberator_api"`; live check `RESULT: PASS` |
| 2026-11-26 | `LIB-RCA-021` | เช้า `09:02` กด Login Liberator รายงาน `VALID` แต่เซสชันมาหลุดตอน `09:34:45` พอเข้าใหม่ตอน `09:35:54` / `09:36:39` ติด `HTTP 403 Forbidden (https://webapi.liberator.co.th/login)` จนผู้ใช้ต้อง Restart เครื่อง Homelab (`09:38`) ถึงล็อกอินผ่าน (`09:40`) | 3 ปัจจัยร่วม: (1) JWT 24 ชม. ของเมื่อวาน (`25 พ.ย. 09:34:45`) เหลืออายุ ~32 นาทีตอน `09:02` แต่ระบบเช็กแค่ `> 30s` จึงไม่ขอ OTP ต่ออายุให้พ้น `17:15`; (2) `ctx.clear_cookies()` ลบคุกกี้ `visid_incap_*`/`incap_ses_*` ของ Imperva WAF ทั้งโปรไฟล์ + `trading_facade` ก๊อปคุกกี้เบราว์เซอร์ไปยิงด้วย `python-httpx` นอกเบราว์เซอร์; (3) การกด `Force Login` ซ้ำใน 45 วิชนหน้าต่าง Rate-limit ~3.5 นาทีของ Imperva (การรีบูต NUC ไม่ได้เปลี่ยน Public IP `58.8.168.181` แต่ช่วยเพราะพักทราฟฟิก 208 วิ + ปิดซ็อกเก็ตค้าง) | 🟢 RESOLVED (2026-11-26) — ลบเฉพาะคุกกี้ Auth (`api-token`/`ws-token`/`ws-url*`) เก็บคุกกี้ Imperva ไว้ + ปิด `python-httpx` quote replay ฝั่ง LIB + ต่ออายุอัตโนมัติเมื่อ `exp < 17:15` + โหมด `cooldown_403` (210s) ปิดพัก Chrome `:9334` อัตโนมัติโดยไม่ต้องรีบูตเครื่อง + เตือน `09:30` & แบนเนอร์บน MiniApp |

---

## 🔬 รายละเอียดเชิงลึกรายเหตุการณ์ (Incident Deep Dives)

### 📌 Incident `LIB-RCA-001`: 3-Attempt Lockout Risk & Strict Ref Code Matching
* **วันและเวลา:** 2026-10-03 13:10 น.
* **อาการ (Symptom):**  
  ระบบส่งคำขอ OTP ไปยัง Liberator ซึ่งหน้าจอกำหนด `(ref. code: NOQO)` แต่ระบบหยิบ OTP เก่าจากรอบก่อนหน้า `(Ref: KCNX)` มาเตรียมกรอก ซึ่งหากกรอกผิดสะสมเกิน 3 ครั้ง บัญชี Liberator จะถูกระงับ (Account Locked) ทันที
* **การสืบหาต้นตอ (Root Cause Analysis):**  
  ใน [app/services/kdeconnect_service.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/app/services/kdeconnect_service.py) มีโค้ด Fallback `candidate_payload = payload` ที่อนุญาตให้หยิบข้อความ SMS ล่าสุดที่พบในรอบ 5 นาทีมาใช้สำรอง หาก SMS ใหม่ยังเดินทางมาไม่ถึงจากปัญหาเครือข่ายมือถือล่าช้า ทำให้ระบบหยิบ OTP เก่าของ Ref: KCNX มาแทน
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**  
  1. **Strict Ref Matching:** ปรับปรุงเงื่อนไขใน `kdeconnect_service.py`: เมื่อมีการระบุ `norm_expected_ref` จะไม่อนุญาตให้เซ็ตหรือคืนค่า `candidate_payload` ที่มี Ref Code ขัดแย้งกันอย่างเด็ดขาด
  2. **Extended Timeout to 180s:** ปรับเวลา Timeout รอรับ SMS จาก 90 วินาที เป็น 180 วินาที เพื่อรองรับความล่าช้าของเกตเวย์ SMS ผู้ให้บริการ
  3. **Visual Screen Confirmation:** ใส่การไฮไลต์สีกรอบเขียวนีออน (`#00E676`) บนช่องกรอกใน Chrome และหน่วงเวลา Safety Hold 4 วินาทีก่อนกดส่งคำตอบ เพื่อให้ผู้พัฒนาสามารถตรวจเช็กความถูกต้องบนหน้าจอได้ด้วยตาเปล่า

---

### 📌 Incident `LIB-RCA-002`: PydanticAI / LLM Polling Rate Limit (HTTP 429)
* **วันและเวลา:** 2026-10-03 13:06 น.
* **อาการ (Symptom):**  
  ในระหว่างวนลูปดักจับ OTP ปรากฏข้อความแจ้งเตือน `429 Too Many Requests: Quota exceeded for metric: generativelanguage.googleapis.com`
* **การสืบหาต้นตอ (Root Cause Analysis):**  
  เมื่อ `kdeconnect-cli` ดึงรายการ Notification ทั่วไปในโทรศัพท์ (เช่น ข่าว, การแจ้งเตือนระบบ) ฟังก์ชัน `extract_otp_from_text` ใน [app/ai/otp_agent.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/app/ai/otp_agent.py) ที่ไม่พบ OTP จาก Regex จะส่งข้อความที่ไม่เกี่ยวข้องทั้งหมดไปให้ Gemini ประมวลผล ทำให้ชนเพดาน Free Tier 5 requests/minute ทันที
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**  
  เพิ่มตัวกรอง **Keyword & Digit Pre-Filter** ก่อนเรียก LLM:
  ```python
  has_otp_hint = any(w in clean_text.lower() for w in ["otp", "code", "ref", "รหัส", "verify", "verification", "sms", "liberator", "krungsri", "password"])
  has_digits = bool(re.search(r'\d{3,}', clean_text))
  if (model_override or is_gemini_configured()) and (has_otp_hint or has_digits):
      ...
  ```
  ข้อความที่ไม่มีคำใบ้เกี่ยวกับรหัสยืนยันหรือตัวเลขเลยจะถูกตัดทิ้งทันทีในระดับมิลลิวินาที ไม่เปลือง Quota API

---

### 📌 Incident `LIB-RCA-003`: Missing Schema Enums in Driver
* **วันและเวลา:** 2026-10-03 13:09 น.
* **อาการ (Symptom):**  
  `NameError: name 'AuthStatus' is not defined`
* **การสืบหาต้นตอ (Root Cause Analysis):**  
  ใน [app/brokers/liberator/driver.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/app/brokers/liberator/driver.py) มีการเรียกใช้ Enum `AuthStatus.AUTHENTICATED` และ `BrokerPlatform.LIBERATOR` แต่ตอน Import มีเพียง `LoginResult`
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**  
  เพิ่ม `LIBERATOR` เข้าไปใน `BrokerPlatform` Enum ใน [app/schemas/auth.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/app/schemas/auth.py) และ Import `AuthStatus, BrokerPlatform` เข้ามาใน `driver.py` ครบถ้วน

---

### 📌 Incident `LIB-RCA-004`: Unicode En-Dash in Negative Numbers
* **วันและเวลา:** 2026-10-03 13:21 น.
* **อาการ (Symptom):**  
  ค่า Unrealized PnL หรือ Realized PnL ที่ติดลบ (เช่น `–11.61`, `–270.07`, `–301.01`) เมื่อแปลงผ่าน `parseFloat()` ใน JavaScript หรือ `float()` ใน Python ให้ผลลัพธ์เป็น `NaN` หรือ `0.0`
* **การสืบหาต้นตอ (Root Cause Analysis):**  
  Liberator WebTrade ใช้ตัวอักษร **Unicode En-Dash (`–`, `\u2013`)** ในการแสดงผลค่าติดลบ ซึ่งไม่ใช่เครื่องหมายขีดลบมาตรฐาน ASCII Minus (`-`, ASCII 45) ทำให้ Parser ตัวเลขมาตรฐานล้มเหลว
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**  
  สร้างฟังก์ชัน Normalizer ก่อนแปลงตัวเลขทุกจุด:
  ```javascript
  function cleanNum(val) {
      if (!val) return 0.0;
      let s = val.toString().replace(/,/g, "").replace(/–/g, "-").replace(/%/g, "").trim();
      return parseFloat(s) || 0.0;
  }
  ```

---

### 📌 Incident `LIB-RCA-005`: Multi-Table Row Collision (Orders vs. Portfolio)
* **วันและเวลา:** 2026-10-03 13:22 น.
* **อาการ (Symptom):**  
  มีสัญลักษณ์หุ้นแปลกปลอมชื่อ `14560` ปรากฏอยู่ในรายชื่อหุ้นพอร์ตโฟลิโอ (Holdings)
* **การสืบหาต้นตอ (Root Cause Analysis):**  
  หน้าเว็บ Liberator Portfolio แสดงตารางหลายชุดในหน้าเดียวกัน ได้แก่:
  1. ตาราง Portfolio Holdings (Table 0)
  2. ตาราง 5-Bid/Offer Depth (Table 1)
  3. ตาราง Order Status (Table 2)  
  การใช้ Selector รวมแบบ `document.querySelectorAll("table tr")` ทำให้แถวของคำสั่งซื้อขาย `#14560` ซึ่งมีรูปแบบคล้ายแถวหุ้นถูกประมวลผลเข้ามาเป็นหุ้น
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**  
  ใช้ **Deterministic Table Header Isolation**:
  - หาตารางที่ `thead` มีคำว่า `symbol` และ `in port` -> ใช้เป็นตาราง Holdings เท่านั้น
  - หาตารางที่ `thead` มีคำว่า `order #` และ `side` -> ใช้เป็นตาราง Order Status เท่านั้น
  - ใส่ Regex Validation กำกับชื่อสัญลักษณ์หุ้น `^[A-Z][A-Z0-9.\-]{1,9}$` และห้ามเป็นตัวเลขล้วน `!/^\d+$/.test(symbol)`

---

### 📌 Incident `LIB-RCA-006`: Stale (~24h) JWT Remembered as a Valid Session
* **วันและเวลา:** 2026-10-05 (ตรวจพบช่วง Startup)
* **อาการ (Symptom):**
  ระบบ Startup พบไฟล์ `data/liberator_session.json` และรายงานว่า Liberator พร้อมใช้งาน
  แต่เมื่อตรวจสอบสถานะจริงกลับถูก Redirect ไปหน้า `/login` ทำให้ดึงพอร์ต/ยอดเงินไม่ได้
* **การสืบหาต้นตอ (Root Cause Analysis):**
  `LiberatorDriver.verify_saved_session()` เดิมตรวจแค่ "ไฟล์มีอยู่ไหม" + "หลัง navigate แล้ว URL เป็น login ไหม"
  แต่ **ไม่เคย decode/validate ค่า `exp` ของ JWT** ในคุกกี้ `api-token` / `ws-token`
  Liberator ออก JWT อายุราว **24 ชั่วโมง** (หลักฐานจริงจากไฟล์: `exp = 1791094359` → 2026-10-04 13:12:39 น.
  ขณะที่ไฟล์ถูกบันทึกเมื่อ 2026-10-03 06:12:42 UTC) เมื่อรันวันที่ 2026-10-05 JWT จึงหมดอายุไปแล้ว
  แต่โค้ดยังถือว่า session ที่ "จำไว้" นั้นใช้ได้ (ขัดกับ Anti-Mock Guardrail / Invariant 1)
* **Edge Cases ที่พบ (Edge Cases Identified):**
  - ไฟล์ session อาจมีเพียงคุกกี้กันบอตของ Incapsula (`visid_incap_*`, `nlbi_*`, `incap_ses_*`) โดยไม่มี JWT เลย → ต้องไม่ throw และต้องปล่อยให้ตรวจ DOM ต่อ
  - JWT ที่ใกล้หมดอายุ (เหลือ < safety margin 60 วินาที) ควรถูกปฏิเสธล่วงหน้าเพื่อกัน race condition ระหว่าง login
  - ต้องถอด `exp` จาก JWT ก่อน แล้วค่อย fallback ไปที่ฟิลด์ `expires` ของคุกกี้ถ้าถอด JWT ไม่ได้
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**
  เพิ่ม helper ใน [app/brokers/liberator/driver.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/app/brokers/liberator/driver.py):
  ```python
  def _session_token_expiry(self) -> Optional[int]:
      # decode JWT payload ของคุกกี้ api-token / ws-token -> คืนค่า exp (Unix sec)
      ...
      return jwt_exp if jwt_exp is not None else fallback_exp

  def _saved_session_expired(self, safety_margin_seconds: int = 60) -> bool:
      exp = self._session_token_expiry()
      if exp is None:
          return False  # ตรวจไม่ได้ -> ให้ไปตรวจ DOM ต่อ ไม่ block
      return exp <= int(time.time()) + safety_margin_seconds
  ```
  แล้วเรียกที่ต้น `verify_saved_session()`:
  ```python
  if self._saved_session_expired():
      self.status = "DISCONNECTED"
      return False
  ```
  ทำให้ session ที่ JWT หมดอายุถูกปฏิเสธทันที (< 1 ms) โดยไม่ต้อง launch browser แล้วบังคับเข้าสู่ fresh login
* **เทสต์ที่พิสูจน์ (Regression Tests):** [tests/test_liberator_session.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/tests/test_liberator_session.py)
* **ข้อคิดเห็นและแนวทางจากผู้ใช้ (User Feedback & Context):**
  Startup ไม่ควร auto-login Liberator แบบ headed (เสี่ยงกระตุ้น 2FA SMS OTP โดยพลการ ผิด Invariant 7)
  ให้รายงานสถานะจริงเป็น "LIBERATOR OFFLINE" และให้ผู้ใช้กด 'Connect All Brokers' บน `/console` เมื่อต้องการเชื่อมต่อ
  (ดูงาน Hardware Bridge ที่เกี่ยวข้อง: [rca/shared/rca_kdeconnect_bridge.md](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/rca/shared/rca_kdeconnect_bridge.md))


---

### 📌 Incident `LIB-RCA-007`: Preflight False-Positive — `os.path.exists()` Is Not Session Validity
* **วันและเวลา:** 2026-10-05 (ระหว่างทดสอบ Stage 3 — Liberator WebTrade Session Gate)
* **อาการ (Symptom):**
  - `scripts/preflight_check.py` (รัน 18:16) รายงาน:
    ```
    ✅ Liberator WebTrade: Saved session exists (data/liberator_session.json)
    ```
    ซึ่งผู้ใช้อ่านแล้วเข้าใจว่า Liberator พร้อมใช้งาน
  - แต่เมื่อรัน Stage 3 จริง (`stage3_verify_liberator_session`) ได้ผลตรงข้าม:
    ```
    [WARNING] Liberator saved session JWT expired/insufficient (exp=1791094359, now=1791199325, remaining=-104966s). Forcing fresh login.
    [INFO]    Liberator saved session JWT is EXPIRED. Discarding stale session.
    ⚠️  LIBERATOR OFFLINE: No valid (unexpired) Liberator session was found.
    STAGE3_RESULT=False elapsed=0.0s
    ```
  - `remaining=-104966s` ≈ **หายไปแล้ว ~29 ชั่วโมง**
* **การสืบหาต้นตอ (Root Cause Analysis):**
  - [scripts/preflight_check.py](file:///home/araya-sawasdichai/Documents/antigravity/InvestmentHomelab/scripts/preflight_check.py) L120-122 ใช้ **`os.path.exists(lib_path)`** เป็นเกณฑ์เดียว
    แล้วพิมพ์ `✅ Saved session exists` → เป็นแค่ "ไฟล์มีอยู่" ไม่ใช่ "session ยังไม่หมดอายุ"
  - ขณะเดียวกัน `LIB-RCA-006` แก้ให้ `liberator_driver.verify_saved_session()` **decode JWT `exp`** และปฏิเสธ session ที่หมดอายุแล้ว (ทำงานถูกต้องจริง — ยืนยันจากการรันครั้งนี้)
  - ⇒ เกิด **contradiction 2 แหล่งความจริง**: preflight (เช็คไฟล์) พูดว่า ✅ แต่ driver (เช็ค `exp`) พูดว่า ❌
  - รากของปัญหาเชิงออกแบบ: preflight ไม่ได้ **reuse** ตรรกะ validation ตัวเดียวกับ driver (duplicated/weaker check)
* **Edge Cases ที่พบ (Edge Cases Identified):**
  - "ไฟล์ session มีอยู่" ≠ "session ใช้ได้" — โดยเฉพาะ session ที่หมดอายุแบบ TTL/JWT
  - ปัญหาเดียวกันมีอยู่กับ **Click2Win**: `scripts/preflight_check.py` L113-115 ใช้ `os.path.exists("data/click2win_session.json")` เช่นกัน
  - อาการนี้ **หลอกตาแบบ false-positive** คล้าย `KDE-RCA-002` (รายงานพร้อมทั้งที่ยังไม่พร้อม) — คนละ component แต่ pattern เดียวกัน
  - การแก้ที่ driver แต่ไม่แก้ที่ preflight ทำให้เอกสาร/เครื่องมือขัดกัน (ผิดหลัก Zero-Contradiction) แม้ตัว automation หลักจะถูกต้องแล้ว
* **วิธีแก้ปัญหาที่แนะนำ (Recommended Solution — ยังไม่ลงมือ เพราะอยู่นอก scope):**
  1. ให้ preflight เรียกใช้ตัวตรวจเดียวกับ driver แทน `os.path.exists` เช่น
     `liberator_driver.saved_session_expired()` / `session_token_expiry()` แล้วรายงานผลลัพธ์จริง
  2. แสดงผล 3 สถานะให้ชัดเจน: `✅ Active (เหลือ Ns)` / `⚠️ EXPIRED (เกินมา Ns — ต้อง reconnect)` / `ℹ️ No saved session`
  3. ทำเช่นเดียวกันกับ Click2Win เพื่อไม่ให้เกิด contradiction ซ้ำ
  4. เพิ่ม Unit Test กัน regression (ไฟล์มีอยู่แต่ `exp` ผ่านมาแล้ว → ต้องรายงาน EXPIRED ไม่ใช่ ✅)
* **หมายเหตุความปลอดภัย (Anti-Mock / Invariant 7):**
  Stage 3 **ทำงานถูกต้องแล้ว** — ตรวจพบ session หมดอายุ, ทิ้งไฟล์ stale, และ **ไม่** สั่ง headed login ที่จะกระตุ้น 2FA SMS
  โดยพลการ (`start_homelab.py` L454-458) ⇒ สิ่งที่ต้องแก้คือ *ความถูกต้องของรายงาน preflight* ไม่ใช่ logic ของ Stage 3
* **ข้อคิดเห็นและแนวทางจากผู้ใช้ (User Feedback & Context):**
  - ผู้ใช้สั่งให้ทดสอบ "Step 3" ต่อหลัง Stage 2 ผ่าน → นำมาซึ่งการค้นพบ false-positive นี้
  - แนวปฏิบัติของผู้ใช้: ทุกการทดสอบต้องมีหลักฐานจริงและต้องไม่รายงานความพร้อมเกินจริง (Zero Hallucination)
* **✅ Reconciliation (2026-10-06) — ปิดเหตุการณ์:**
  - Liberator: `scripts/preflight_check.check_liberator_session()` เรียก
    `app.brokers.liberator.session_health.session_health()` (decode JWT `exp` ตัวเดียวกับ driver)
    → รายงาน `EXPIRED` / `Session active` ตามจริง (ไม่ใช่ `os.path.exists` อีกต่อไป)
  - Click2Win (SIMULATION): ใช้ `click2win_session_status()` — presence + age + cookie count, ไม่มี ✅ ปลอม
  - Krungsri: ปิดช่องโหว่เดียวกันใน **`KSS-RCA-011`** ผ่าน
    `app.brokers.krungsri.session_health.session_file_info()` (presence + age + `needs_fresh_login`)
  - Regression tests: `tests/test_preflight_check.py` (render: expired/active/no-session/undeterminable +
    Krungsri expired/no-session/recent) — **22 passed**
  - หลักฐานสด (รันจริง 2026-10-06 22:5x): `⚠️ Liberator WebTrade: Saved session EXPIRED (~14413s ago)`

---

## 🧪 Live Verification Evidence (2026-10-05) — ยืนยันว่า Fix `LIB-RCA-006` ทำงานจริง

ทดสอบ Liberator WebTrade headed login ผ่าน harness แบบ checkpoint-gated
(`/tmp/liberator_stepwise_login.py`), headed Chrome บน `DISPLAY=:0`, หยุดยืนยันผู้ใช้ทุก gate — **ผ่านทุก gate**

| Gate | ผลลัพธ์ |
| :-- | :-- |
| Staleness (โหลด saved cookies → ยิง protected `/Portfolio`) | ถูก Redirect ไป `/login` → ยืนยัน `LIB-RCA-006` ปฏิเสธ JWT ที่หมดอายุ ~30 ชม. ถูกต้อง |
| Credentials → 2FA | `.../otp?telNo=061XXX6363`, Ref `JOXV` |
| OTP auto-capture (KDE) | `MASKED=84****` (ref ตรง) → submit → เด้งเข้า `.../Market` (dashboard) |
| Portfolio + persist | final `.../Portfolio`; เขียน `data/liberator_session.json` ใหม่; driver `saved_expired=False`, `token_exp=1791288007` |

* **ยืนยัน Symptom:** saved session JWT หมดอายุ (~24 ชม. TTL) และ guard `LIB-RCA-006` ทำงานตามออกแบบ
* **Zero-Contradiction:** `LIB-RCA-007` **ยังเปิดอยู่** — `scripts/preflight_check.py` ยังรายงาน
  `✅ Saved session exists` (เช็คแค่ไฟล์) ขณะที่ driver รายงาน EXPIRED ⇒ ต้อง reconcile ต่อไป
* **Non-Destructive (Invariant 8):** ไฟล์ stale ถูกเก็บสำรองไว้ที่ `data/liberator_session.stale.bak.json`
* **Anti-Mock:** ใช้ค่า credential จาก `.env` จริงเท่านั้น ไม่มี mock/ค่าปลอมใด ๆ ในขั้นตอนนี้

---

## 🛡️ Loop 1 D1–D3 — Fail-Closed Board Reading & Order-Identity Gate (2026-10-15)

### 📌 Incident `LIB-RCA-019`: ต่อราคาบนราคาที่อ่านไม่ได้ + amend โดยไม่พิสูจน์ symbol

* **วันและเวลา:** 2026-10-15 (TASK-loop1, D1–D3 — LINE CLI `/nego lib`)
* **อาการ (Symptom):**
  1. ราคา Bid1/Offer1 อ่านไม่ได้ (ไม่มีหน้า WebTrade / depth table ไม่มี / JS error) แต่ `/nego lib` ยัง **ไม่หยุด** —
     planner มองว่าเป็น quote ปกติ แล้วเดินหน้า amend ต่อ (ราคาที่คำนวณได้มาจาก `None`)
  2. amend ผ่าน `LiberatorDriver.change_order(order_no, new_price)` กด `Change` ได้ **โดยไม่รู้เลยว่าแถวนั้นเป็นหุ้นอะไร**
     ⇒ ถ้า order number ตกไปอยู่แถวอื่น (ตาราง re-render / order ถูก match ไปแล้ว) จะแก้ออเดอร์ **ผิดตัว**
  3. เมื่อ amend ล้มเหลวเพราะ "อ่านราคาไม่ได้" การ์ดที่ส่งเข้า LINE เป็นตาราง per-order ปกติ
     (`skip`/`fail`) → ดูเหมือน "ตัดสินใจตามนโยบาย" ไม่ใช่ "ระบบอ่านข้อมูลไม่ได้"
* **การสืบหาต้นตอ (Root Cause Analysis):**
  * **Data contract (schema):** `get_market_bid_offer()` เวอร์ชันก่อนหน้า (HEAD) fail-closed ด้วย dict ที่
    **ไม่มี** `success`/`status` เลย — มีแค่ `source="unavailable"` + ค่า `None` ทุกช่อง — ฝั่ง caller
    (`_plan_nego`) จึงเช็คได้แค่ `source` ⇒ envelope รูปแบบใหม่ (`success=False`, `status="QUOTE_UNAVAILABLE"`)
    **หลุดผ่านเงื่อนไข** ได้ถ้าไม่รู้จัก (และ `_unknown_quote()` เป็น helper ฝั่ง KSS TradeMan เท่านั้น ไม่มีใน Liberator)
  * **Call-site:** `_broker_modify('lib')` ส่งต่อไป `liberator_plugin.change_order(order_no, new_price)` ทันที
    โดยไม่ re-check ราคา — ทั้งที่เวลาผ่านไประหว่าง plan → amend ราคาอาจตายไปแล้ว
  * **Live DOM/Identity:** `change_order()` เดินตรงไปกด `Change` ตาม `order_no` โดยไม่ยืนยัน symbol ของแถวจริง
    ⇒ ไม่มีหลักฐานยืนยันตัวตนออเดอร์ก่อนการเปลี่ยนแปลงสภาพ (mutating action)
* **Edge cases ที่พบ:**
  * quote อ่านได้แต่เป็น **หุ้นอีกตัว** (`symbol` ใน envelope ≠ symbol ที่ขอ)
  * ด้านที่ต้องใช้ราคาว่าง (`BUY/Cover` ต้องใช้ `bid_1`, `SELL/Short` ต้องใช้ `offer_1`) → `None` = ไม่มีฐานราคา
  * หน้าที่เปิดอยู่คนละ URL (`.../Order`) → ต้องกลับไป `.../Portfolio` ก่อนอ่าน depth
  * ไม่มีหน้าเว็บเลย (`page is None` / ปิดไปแล้ว) → ต้อง error ทันที ไม่พยายามเดา
  * ราคาที่ row แสดงหลัง amend ไม่ตรงกับที่สั่ง → ต้องคงสถานะ *unverified* (Anti-Mock) ไม่ใช่ success
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**
  1. **D1 — Explicit envelope:** `get_market_bid_offer()` คืน
     `{"success": False, "status": "QUOTE_UNAVAILABLE", "symbol": <symbol ที่ขอ>, "source": "unavailable", "bid_1/offer_1/last": None, "error": <เหตุผล>}`
     ทุกเส้นทางที่อ่านไม่ได้ (ไม่มีหน้า / symbol ไม่มีใน master list / กระดานตอบเป็นหุ้นอื่น / JS error) และคืน
     `{"success": True, "status": "OK", "symbol": <normalised>, "source": "liberator_api", ...}` เมื่ออ่านได้
     — **D3 (2026-10-15) ย้ายแหล่งอ่านจาก depth table บนจอไปเป็น quote API: ดู `LIB-RCA-020`**
     → `_plan_nego()` ใช้เงื่อนไข `quote.get("success") is False or quote.get("source") == "unavailable"` = skip (fail-closed)
  2. **D3 — Fence ชั้นที่ 2 ใน `_broker_modify('lib')`:** re-read quote **ก่อน** เรียก driver —
     อ่านไม่ได้ / symbol ไม่ตรง / ด้านที่ต้องใช้เป็น `None` ⇒ คืน `{"success": False, "status": "QUOTE_UNAVAILABLE", "unavailable": True}`
     โดย **ไม่เรียก driver เลย** (Anti-Mock: ไม่มีอะไรถูกกดบนเบราว์เซอร์)
  3. **D3 — Symbol gate ใน `change_order(..., expected_symbol=...)`:** อ่านแถวจริง (`tr:has(input[id='<order_no>'])`)
     แล้วเทียบ symbol ก่อนกด `Change` — ไม่ตรง ⇒ `status="SYMBOL_MISMATCH"` + `expected_symbol`/`actual_symbol`, **0 clicks**
     (เช็ค *ก่อน* status guard: identity มาก่อน state) ; `negotiate_price()` ส่ง `expected_symbol` ของออเดอร์ที่เลือกเองเสมอ
  4. **Batch halt:** `_NEGO_HALT_STATUSES = ("QUOTE_UNAVAILABLE", "SYMBOL_MISMATCH")` — เจอสถานะนี้ใน `/nego`
     ⇒ **หยุดทั้ง batch** (ไม่กดออเดอร์ที่เหลือ) + push การ์ด `unavailable_card()` ที่พูดตรง ๆ ว่า
     "อ่านข้อมูลไม่ได้ / session หมดอายุ — /login lib" แทนตาราง per-order ปกติ และ return `{"halted": True, "halt_status": ...}`
* **หลักฐาน (Automated Evidence — Loop 1):**
  * `tests/test_liberator_change_order.py` — 5 เคส fail-closed ของ `get_market_bid_offer()` + 4 เคส symbol gate
    (ยืนยัน `parts["change"].clicks == 0` และ `scrape_portfolio` ไม่ถูกเรียกเมื่อปฏิเสธ) + plugin passthrough
  * `tests/test_line_cli_flow.py` — 4 เคส `_broker_modify('lib')` LIVE (quote ตาย / คนละ symbol / ด้านว่าง / ยิง symbol ลงไปจริง),
    2 เคส `/nego lib` halt พร้อมการ์ด "อ่านข้อมูลไม่ได้", 1 เคส batch ปกติยังได้การ์ดต่อราคา, 1 เคส envelope `success=False` → skip
  * รวม 31 + 82 = 113 เทสต์ผ่าน (`verify_changes.py` exit 0 ทั้ง unit)
* **Zero-Contradiction:** runbook `learned_workflows/liberator/liberator_portfolio.md` §5 (protocol steps 3/6 + mermaid)
  และ §8 (quote envelope) ถูกอัปเดตพร้อมกันในรอบนี้

---

### 📌 Incident `LIB-RCA-020`: Quote ที่อ่านจากจอไม่พิสูจน์ตัวหุ้น — กระดาน key ด้วย orderBookId

* **วันและเวลา:** 2026-10-15 (TASK-loop1-3, D3 — LIB `/nego` fail-closed hardening)
* **อาการ (Symptom):**
  1. `/nego lib BCH` คำนวณราคา amend จาก Bid1/Offer1 ที่อ่านจาก depth table บนจอ — แต่ table นั้น
     **ไม่มีชื่อหุ้นอยู่ในตัวเลย** ⇒ ไม่มีทางยืนยันได้ว่าตัวเลขเป็นของ symbol ที่ขอ
  2. หลักฐานสด (headed + ดัก network): เปิด `/Portfolio`, พิมพ์ `BCH` + `Enter` แล้วกระดานยิง
     `POST /vb/stock/bid-offer {"orderBookId": 65781}` → ตอบ `n:"A"`,
     `ne:"AREEYA PROPERTY PUBLIC COMPANY LIMITED"` — **คนละหุ้นกับที่ขอ** (ของจริง `BCH` = `65566`)
  3. `_plan_nego()`/`change_order()` ที่เชื่อตัวเลขนั้น ⇒ เสี่ยงต่อราคา amend จาก quote ของหุ้นอื่น
     (และถ้า tick/uptick คำนวณจากหุ้นผิดตัว จะยิ่งอันตราย)
* **การสืบหาต้นตอ (Root Cause Analysis):**
  * **Live DOM:** การเลือก symbol ผ่าน `#SearchSymbolList-setBuySellFooter` + `Enter` เป็น **async** —
    จอและ depth table ยัง render ของ symbol ก่อนหน้าจนกว่าคำขอใหม่จะกลับมา; `<thead>` ของ depth table
    มีแค่ `Bid`/`Offer` ไม่มี id/attribute ผูกกับ symbol ⇒ **DOM ไม่มีหลักฐาน identity ให้ตรวจสอบ**
  * **Data schema:** ข้อมูลหุ้นทั้งหมด key ด้วย **`orderBookId` (ตัวเลข)** ไม่ใช่ symbol text.
    `GET /vb/config` → `result.data.config.set.securities` = 3,956 แถวแบบ positional
    `[SYMBOL, orderBookId, market, kind, …]` (`tfex.securities` อีก 1,433 แถว) = แหล่ง map เดียวที่เชื่อถือได้
  * **Session/context:** cookie jar เดิมใช้ได้ผ่าน `page.request` (APIRequestContext แชร์ cookie กับ context)
    ⇒ อ่าน quote ผ่าน API ได้โดยไม่ต้อง navigate ไป `/Portfolio` และไม่ต้องแตะกระดานเลย
* **Edge cases ที่พบ:**
  * symbol ไม่อยู่ใน `/vb/config` (พิมพ์ผิด/ไม่รองรับ) → fail-closed ไม่เดา id
  * ชื่อซ้ำข้ามตลาด (`set` vs `tfex`) → ต้องสแกน `set` **ก่อน** `tfex`
  * `orderBookId` มาเป็น **string** (`"65566"`) ไม่ใช่ int ⇒ ต้อง cast
  * `bp`/`op` เป็น string และช่วง halt/pre-close อาจเป็น `"0"` ⇒ ต้องไม่ตีความเป็นราคา
  * `/vb/config` ตอบ HTTP ไม่ใช่ 200 (session หลุด) → fail-closed ทันที ไม่ retry วน
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**
  1. `_resolve_order_book_id()`: `GET /vb/config` → `_extract_order_book_id()` (สแกน `set` → `set50if` → `tfex`)
  2. `_fetch_stock_info()`: `POST /vb/stock/info {"orderBookIds":[<id>]}` → `result.list[0]`
  3. **Symbol gate:** `n` ต้องเท่ากับ symbol ที่ขอ — ไม่ตรง ⇒ `_quote_unavailable(..., "SYMBOL_MISMATCH")`
     (ทิ้ง **ทุก** ตัวเลขเป็น `None` ไม่ใช่แค่เปลี่ยน label)
  4. map `bp`→bid_1, `op`→offer_1, `l`→last, `prior`→prior_close, `cl`→ceiling, `fl`→floor
  5. `source="liberator_api"` (ผู้เรียกเดิมยังใช้ `bid_1/offer_1/last` + `success` เหมือนเดิม — ไม่ breaking)
* **หลักฐาน (Live Evidence — 2026-10-15):**
  * `scripts/liberator/probe_liberator_board_symbol.py` (headed, ดัก XHR) → เจอ endpoint จริง +
    เคส stale board (`orderBookId 65781` = `A`) + `65566` = `BCH`
  * `scripts/liberator/probe_liberator_quote_api.py` → ยืนยัน schema ของ `/vb/config`,
    `/vb/stock/info` (`n:"BCH"`, `l:11.3`, `bp:"11.3"`, `op:"11.4"`, `prior:11.2`, `cl:14.5`, `fl:7.85`)
    และ `/vb/stock/bid-offer` (10 ระดับ `bp/bv/op/ov`)
  * `scripts/liberator/live_check_quote_gate.py` → รัน **โค้ด production จริง** กับ broker สด:
    `BCH` = `success=True / source=liberator_api / bid1=11.3 / offer1=11.4 / ceiling=14.5 / floor=7.85`,
    `ZZZZ` = `QUOTE_UNAVAILABLE` ไม่มีตัวเลขหลุด ⇒ `RESULT: PASS` (exit 0)
  * `tests/test_liberator_change_order.py` — 7 เคส quote API (unknown symbol / empty record / no prices /
    verified quote / **another symbol → SYMBOL_MISMATCH** / request error / `_extract_order_book_id` mapping)
  * `tests/test_line_cli_flow.py` — +3 e2e `/nego lib …` (symbol filter, order_no filter, G5 "ห่างเกิน 3 tick" → skip)
  * `verify_changes.py` → PASS (162 เทสต์)
* **Zero-Contradiction:** runbook §8 เขียนใหม่ทั้งหัวข้อ (จาก depth-table DOM → quote API + symbol gate),
  ปรับ `source="liberator_board"` → `"liberator_api"` ใน `LIB-RCA-019` แล้ว

---

### 📌 Incident `LIB-RCA-021`: Morning Near-Expiry JWT Trap & Imperva WAF HTTP 403 on Re-Login
* **วันและเวลา:** 2026-11-26 09:02 – 09:40 น.
* **อาการ (Symptom):**
  1. เวลา `09:02:05` ผู้ใช้กด Login บน MiniApp ระบบแจ้งว่าเซสชัน Liberator `VALID` แต่พอถึงเวลา `09:34:45` เซสชันหลุดไปหน้า `/login` ก่อนตลาดเปิด
  2. เวลา `09:35:54` (กด Login ปกติ) และ `09:36:39` (กด Force Login ซ้ำห่างกัน 45 วินาที) ติด `Liberator ปฏิเสธการเข้าสู่ระบบ (HTTP 403): (403 Forbidden (https://webapi.liberator.co.th/login))`
  3. ผู้ใช้ตัดสินใจ Restart เครื่อง Homelab (`09:37:44` → `09:38:51`) แล้วกด Login ใหม่เวลา `09:40:07` จึงขอ OTP (`Ref: MTDE`) และเข้าใช้งานได้ปกติ
* **การสืบหาต้นตอ (Root Cause Analysis):**
  1. **กับดัก JWT 24 ชม. (`09:34:45`):** การล็อกอินของวันก่อนหน้า (`2026-11-25`) เกิดขึ้นเวลา `09:34:45` ทำให้ `api-token` (อายุคงที่ 24 ชม.) หมดอายุวันที่ `2026-11-26 09:34:45` ตอนกด Login เช้า `09:02:05` โค้ดเดิมตรวจแค่ว่ายังไม่หมดอายุใน 30 วินาที จึงไม่ขอ OTP ใหม่
  2. **Imperva Incapsula WAF (`visid_incap_*` / `incap_ses_*`) & Cookie/TLS Hygiene:**
     - ทั้ง `webtrade.liberator.co.th` (`2965054`) และ `webapi.liberator.co.th` (`2988796`) อยู่หลัง Imperva WAF (`45.223.168.3`)
     - โค้ด `liberator_login()` เดิมสั่ง `await ctx.clear_cookies()` กวาดล้างคุกกี้ทั้งโปรไฟล์ Chrome ทิ้งทุกครั้ง (รวม `visid_incap_*` อายุ 1 ปีของ Imperva) และ `trading_facade._fetch_batch_quotes_via_httpx("lib")` ก๊อปคุกกี้เบราว์เซอร์ไปยิงด้วย `python-httpx` (TLS/UA เป็น Python บน IP เดียวกัน)
  3. **ทำไมการรีบูต NUC ถึงหายทั้งที่ Public IPv4 ไม่เปลี่ยน:** `NUC-Intel` (`192.168.1.48`) ออกเน็ตผ่าน NAT เร้าเตอร์ `Climax_5G` (`58.8.168.181`) การรีบูตเครื่อง NUC จึงไม่ได้เปลี่ยน Public IP แต่ช่วยเพราะ **(ก)** ตัดซ็อกเก็ตค้างของ Chrome `:9334` ทั้งหมด และ **(ข)** ทำให้ไม่มีทราฟฟิกยิงไปหา `*.liberator.co.th` นาน `208 วินาที` (`~3.5 นาที`) จนพ้นหน้าต่าง Rate-limit ชั่วคราวของ Imperva
* **วิธีแก้ปัญหาที่ผ่านการพิสูจน์แล้ว (Proven Working Solution):**
  1. **Surgical Auth Cookie Cleanup:** เปลี่ยนจาก `ctx.clear_cookies()` เป็นการลบเฉพาะคุกกี้ Auth (`api-token`, `ws-token`, `ws-url`, `ws-url-m`) เพื่อรักษาคุกกี้ `visid_incap_*`/`incap_ses_*` ของ `.liberator.co.th` ไว้
  2. **Eliminate Non-Browser Cookie Replay:** ปิด `_fetch_batch_quotes_via_httpx("lib")` ให้ดึง Quote ของ Liberator ผ่าน `extract_broker_cookies_and_batch_quotes` (`fetch()` ในแท็บ Chrome จริง) เท่านั้น
  3. **Market-Close Renewal Horizon (`17:15 BKK`):** เพิ่ม `expires_before_market_close()` ใน `session_health.py` — หากผู้ใช้กด Login เอง (`resume_only=False`) หรือรัน `daily_readiness.py` ในวันทำการและโทเคนจะหมดอายุก่อน `17:15 น.` ให้ต่ออายุขอ OTP ใหม่ทันที (ไม่แตะ `--resume-only` รักษา Invariant 9) พร้อมให้ `PremarketLoginReminder` (`09:30`) เตือนล่วงหน้าและแสดงปุ่ม `ต่ออายุให้พ้นปิดตลาด` บนการ์ด MiniApp
  4. **Auto-Quiet Cooldown (`cooldown_403` = `210s`):** เมื่อ `/va/login` ตอบ `HTTP 403` ให้สั่งปิดพัก Chrome `:9334` อัตโนมัติ งดยิง Probe/Quote ชั่วคราว กั้นการกดยิงซ้ำด้วย `HTTP 429` และแสดงแบนเนอร์นับถอยหลังบน MiniApp เพื่อให้คลายบล็อกได้เองโดยไม่ต้องรีสตาร์ทเครื่อง Homelab


---

### 📌 Incident `LIB-RCA-022`: OMS Split-Brain (`Read-Alive` vs `Write-Revoked`), Revoked-Token Resurrection, 30s Overlay Deadlock, Raw HTML `502` & Wayland Chrome Crash
* **วันและเวลา:** 2026-11-26 14:10 – 16:36 น. (ครอบคลุมการ์ด Trello `Triage` ทั้ง 8 ใบ: `#4SrKS8jl`, `#MHLafCwd`, `#3z5CAuXg`, `#nI2umRQZ`, `#PoWWpD1b`, `#QzOKucZG`, `#JGhytAtN`, `#MldSsAyk`)
* **อาการ (Symptoms ตามการ์ด #1–#8):**
  1. **การ์ด #1 (`4SrKS8jl`) & #4 (`nI2umRQZ`):** หน้าจอพอร์ตและตารางออเดอร์บน Homelab ดูปกติ ดึงยอดเงินสด หุ้นคงเหลือ และรายการคำสั่งได้ครบ แต่พอส่งคำสั่งหรือต่อราคา (`Amend`) กลับขึ้น `Unauthorized` ทุกครั้ง แม้เดินมาปิด-เปิดเบราว์เซอร์หรือรีบูตเครื่อง Homelab ก็ยังติดอาการเดิมหลังเปิดแอป Liberator บนมือถือ
  2. **การ์ด #2 (`MHLafCwd`):** กด Logout ออกจากแอป Liberator บนมือถือแล้ว แต่ฝั่ง Homelab ก็ยังส่งคำสั่งไม่ได้ และกด Reconnect / Force Login ก็ไม่ยอมขอรหัส OTP ใหม่ (กลับไปใช้เซสชันเดิมที่ยังไม่ครบ 24 ชม.)
  3. **การ์ด #5 (`PoWWpD1b`):** การแก้ราคาบนมือถือทำได้สำเร็จตามปกติ ขณะที่หน้าจอ MiniApp แสดงข้อความโค้ด HTML ดิบ (`502 Bad Gateway`) ซ้ำทั้งแบนเนอร์ด้านบนและแผ่นสรุปด้านล่าง
  4. **การ์ด #6 (`QzOKucZG`):** ข้อสงสัยว่าอาการพังเกิดจากจังหวะที่กำลังให้ AI แก้โค้ดชนกับรอบเวลาต่อราคาพอดีหรือไม่
  5. **การ์ด #7 (`JGhytAtN`):** ล็อกอินด้วย Username บนเว็บไม่ได้ แต่ล็อกอินด้วย Email / เบอร์มือถือบนแอปมือถือผ่านเน็ตมือถือได้ปกติ
  6. **การ์ด #8 (`MldSsAyk`):** ภาพหน้าจอเวลา `15:54:03` หลังพยายามกด Login ตอน `15:53:29` แต่ระบบไม่ยิงขอ OTP และยังใช้งานส่งคำสั่งไม่ได้
* **การสืบหาต้นตอ (Root Cause Analysis — 7 กลไกที่ซ้อนทับกัน):**
  1. **จุดเริ่มต้นจริงของเหตุการณ์ (`14:10:59` — ตอบการ์ด #6):**
     - **ไม่ได้เกิดจากการแก้โค้ดระหว่างรอบต่อราคา** แต่เริ่มจากเวลา `14:10:59.115` ที่ Chrome `:9334` แครชด้วย `Fatal Wayland communication error: Broken pipe` (`wayland_event_watcher.cc:78`) จากแฟล็ก `--ozone-platform-hint=auto` บน GNOME Wayland ขณะที่ `session_daemon.py` ไม่ยอมจบโปรเซสและค้างเป็น Zombie (`active tabs: 0`) นาน 25 นาที
     - เวลา `14:14:51` ระบบ `BrokerHealthWatchdog` ส่งแจ้งเตือนด่วนว่าเซสชัน LIB หลุด ทำให้ผู้ใช้เปิดแอป Liberator บนมือถือเพื่อตรวจสอบและจัดการออเดอร์
  2. **พฤติกรรม Split-Brain ของหลังบ้าน Liberator (ตอบการ์ด #1, #2, #4, #5):**
     - **ฝั่งอ่าน (`GET /va/profile`, `POST /va/portfolio`, `POST /va/order`, `GET /vb/config`, `POST /vb/stock/info`)** ตรวจเฉพาะลายเซ็นและวันหมดอายุ 24 ชม. ของคุกกี้ JWT (`api-token`) จึงตอบ `200 OK` ตลอดวันแม้ล็อกอินซ้อนบนมือถือ (`Read-Alive`)
     - **ฝั่งส่งคำสั่งของ OMS (`PUT /va/order`, `POST /va/order/pre-place`, `POST /va/order/place`, `POST /va/order/cancelled`, `POST /va/check-pin`)** บังคับเจ้าของสิทธิ์ส่งคำสั่งได้ทีละ 1 อุปกรณ์ตาม `session_id` ล่าสุดที่ผ่าน 2FA เมื่อเปิดบนมือถือจึงเพิกถอนสิทธิ์ส่งคำสั่งของ `session_id` รอบ `09:40:24` บน Homelab ถาวร (ตอบ HTTP 200 `{errorCode != 0, errMsg: "Unauthorized"}`)
     - **ทำไม Logout บนมือถือถึงไม่คืนสิทธิ์ให้ Homelab (การ์ด #2):** OMS เพิกถอน `session_id` เก่าแบบทางเดียว (One-way Supersede) การกด Logout บนมือถือเพียงปิดเซสชันของมือถือลง แต่ไม่มีกลไกยกสถานะ `session_id` เก่าที่ถูกตัดสิทธิ์ไปแล้วให้กลับมาใช้ได้ ต้องล็อกอินขอ OTP ใหม่เท่านั้นจึงจะได้ `session_id` ชุดใหม่ที่มีสิทธิ์ส่งคำสั่ง ส่วนมือถือแก้ราคาได้สำเร็จ (การ์ด #5) เพราะมือถือเป็นผู้ถือ `session_id` ล่าสุดในขณะนั้น
  3. **การชุบชีวิต Token ที่ถูกเพิกถอนซ้ำ 4 จุด (ตอบการ์ด #1, #2, #8):**
     - ปุ่ม `ต่อเซสชันกลับ` เดิมส่ง `force=False` วิ่งเข้า `trigger_cdp_login` ซึ่งล้าง `_LIVENESS_CACHE` ใน RAM ทิ้ง, `session_daemon.py` เขียนคุกกี้เดิมทับลง `data/liberator_session.json` ทุก 5 นาทีเพราะเช็กแค่ `/va/profile == 200`, และ `liberator_login()` ขั้นตอน `1a` (โปรไฟล์ Chrome) และ `1b` (`liberator_session.json`) เชื่อผล `/va/profile == 200` จึงนำ `api-token` รอบ `09:40:24` กลับมาใช้ซ้ำโดยไม่ขอ OTP ใหม่เลย (ในจังหวะการ์ด #8 เวลา `15:53:35` แท็บใหม่ติด Cold-start `/va/profile` `403` แล้วไปโหลด `liberator_session.json` กลับมาใน 9 มิลลิวินาทีจนประกาศ `VALID` ตอน `15:53:39` โดยไม่ขอ OTP)
  4. **DOM Clicker ค้างติด `<div class="overlay">` นาน 30 วินาที และ Auto-Nego ยิงซ้ำ:**
     - `_broker_modify("lib")` เดิมยังใช้ `LiberatorDriver._amend_order_in_place()` คลิกหน้าเว็บ เมื่อ `PUT /va/order` ตอบ `Unauthorized` โค้ด Vue ของเว็บแสดง Toast แต่ไม่ปิด `<div class="overlay">` ทำให้คลิกถัดไปติด Pointer Intercept ค้างนาน 30,000ms และ `NegoScheduler` ยังวนลองออเดอร์ถัดไปซ้ำแทนที่จะหยุดพักฝั่ง LIB
  5. **รหัส `HTTP 502` ชนกับ Cloudflare + แสดง HTML ดิบ 3 จุด + Inbox ตัดข้อความขาด (ตอบการ์ด #5):**
     - `trading_facade.py` คืนรหัส `502` เมื่อแก้ราคาไม่สำเร็จ ชนกับรหัส Bad Gateway ของ Cloudflare Tunnel และ `api.js` / `app.js` นำข้อความ HTML ดิบไปแสดงพร้อมกันทั้งบนแบนเนอร์ด้านบน แผ่นสรุปผลด้านล่าง และ Toast ขณะที่ `line_service._summarize_for_inbox()` เก็บข้อความเพียง 7 บรรทัดแรก (ตัดก่อนถึง `❌ ไม่สำเร็จ`) และบันทึกเป็น `severity="info"`
  6. **Username บนเว็บเทียบกับ Email/เบอร์โทรบนมือถือ (ตอบการ์ด #7):**
     - หน้าเว็บ WebTrade บังคับช่อง Username ความยาว 4–16 ตัวอักษร และเมื่อติดบล็อกชั่วคราวจาก Imperva WAF (`HTTP 403` บน Public IP บ้าน `58.8.168.181`) สคริปต์หน้าเว็บจะล้างช่องรหัสผ่านทิ้งเงียบๆ โดยไม่ขึ้นแจ้งเตือน ขณะที่แอปมือถือรองรับการเข้าด้วย Email/เบอร์โทร และเมื่อสลับไปใช้เน็ตมือถือ AIS Cellular (`15:58:40`) จึงไม่ติด Rate-limit ของ IP บ้าน
* **วิธีแก้ปัญหาที่ดำเนินการครบวงจร (Proven Working Solution — 5 ส่วน):**
  1. **สมุดบัญชี Token ที่ถูกเพิกถอนแบบถาวร (`data/liberator_revoked_tokens.json`) & แยกสถานะ `Read-Alive` / `Write-Revoked`:**
     - บันทึก `sha256(api-token)[:16]` และ `session_id` ลงดิสก์แบบ Atomic เฉพาะกรณีที่ยืนยันว่าถูกปฏิเสธสิทธิ์จริง (`Unauthorized`, `Token Expired`, `HTTP 401` — ไม่รวม `HTTP 403` เปล่าๆ จาก Imperva WAF และไม่รวม PIN ผิด) พร้อมเพิ่มการรอ/ลองซ้ำ `1.5s` เมื่อเจอ Cold-start `/va/profile` `403`
     - แยกสถานะชัดเจน: ฝั่งพอร์ตและรายการคำสั่งยังซิงก์อ่านได้ปกติ (`Read-Alive`) แต่หน้าโบรกเกอร์, Auto-Nego และ Daily Readiness แสดงสถานะ **"อ่านพอร์ตได้ · ส่งคำสั่งไม่ได้"** และไม่ให้การกด Refresh ล้างสถานะกลับเป็นสีเขียวจนกว่าจะได้ Token ชุดใหม่จาก OTP
  2. **Force Fresh OTP Reset โดยคงคุกกี้ Imperva WAF + ปุ่มควบคุมบน MiniApp:**
     - รองรับ `force_fresh=True` / `--fresh` ทั้งใน `session_daemon.py`, `daemon_launcher.py`, `brokers.py` และ MiniApp API โดยสำรอง/ลบ `liberator_session.json` และล้างเฉพาะคุกกี้ Auth (`api-token`, `ws-token`, `ws-url`, `ws-url-m`) + WebStorage Auth **โดยรักษาคุกกี้ `visid_incap_*` / `incap_ses_*` ของ Imperva ไว้ครบถ้วน**
     - บนการ์ด Liberator ใน MiniApp: เมื่อถูกยึดสิทธิ์/เซสชันหลุดจะแสดงปุ่มหลัก **"ขอ OTP ดึงสิทธิ์กลับ"** หน้าการ์ดทันที; เมื่อสถานะเขียวปกติจะแสดงปุ่ม **"ตรวจสิทธิ์ส่งคำสั่ง"** หน้าการ์ด และเก็บปุ่ม **"บังคับขอ OTP ใหม่ (ไม่ใช้ Session เดิม)"** ไว้ในเมนูตั้งค่าเพิ่มเติม พร้อมตรวจ `/va/check-pin` อัตโนมัติใน `scripts/daily_readiness.py` รอบเช้า
  3. **ยิง API ในแท็บโดยตรงครบทั้งแก้ราคา/ส่ง/ยกเลิก + หยุดพัก Auto-Nego ฝั่ง LIB อัตโนมัติ:**
     - อัปเกรด `liberator_change.js`, `liberator_place.js`, `liberator_cancel.js`, `liberator_read.js` และเพิ่ม `liberator_check_pin.js`: ดึง `accountNo` ไดนามิกจาก `/va/profile`, ป้องกัน HTML Non-JSON, ตรวจ `expectedSymbol` + `matched == 0` + ดึง `volume` คงเหลืออัตโนมัติเมื่อส่ง `volume=0` และตัดการถอยกลับไปคลิก DOM เมื่อ API ปฏิเสธคำสั่ง
     - เมื่อพบ `Unauthorized` ระหว่างวัน: พัก Auto-Nego เฉพาะ `LIB` ในรอบนั้นทันที และส่งแจ้งเตือน LINE เพียง 1 ครั้งพร้อมทางลัดไปหน้าโบรกเกอร์โดยไม่ยิง OTP แย่งเซสชันมือถืออัตโนมัติ (Anti-Ping-Pong & Invariant 9)
  4. **ยกเลิก `HTTP 502` ของคำสั่งเทรด/เซสชัน + กรอง HTML ดิบ + แก้ความรุนแรงใน Inbox:**
     - เปลี่ยนรหัสตอบกลับเมื่อคำสั่ง/เซสชันถูกปฏิเสธใน `trading_facade.py` เป็น `409` / `422` / `503` JSON, เพิ่ม `sanitizeRawHtmlError()` ใน `api.js` และ `app.js` สกัด Cloudflare Ray ID แทนการแสดงโค้ด HTML ดิบซ้ำบน-ล่าง และปรับ `line_service._summarize_for_inbox()` ให้เก็บสาเหตุความล้มเหลวครบถ้วนพร้อมติด `severity="error"` อัตโนมัติ
  5. **รัน Chrome ผ่าน X11/XWayland (`--ozone-platform=x11`) & ปิดลูป Zombie Daemon:**
     - เมื่อตรวจพบซ็อกเก็ต X11/XWayland (`/tmp/.X11-unix/X0` บน `DISPLAY=:0`) ให้เปิด Chrome ด้วย `--ozone-platform=x11` แทน Wayland ตรงเพื่อตัดปัญหา `Broken pipe` ถาวร และให้ `run_keepalive_loop()` จบโปรเซสพร้อมล้าง pidfile ทันทีเมื่อโปรเซส Chrome ตาย พอร์ต CDP หลุด หรือเหลือ `active tabs: 0` ต่อเนื่อง
