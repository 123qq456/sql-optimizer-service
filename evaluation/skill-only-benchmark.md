# 纯 Skill 版 SQL 优化能力评测集（20 题）

> 用途：检验**只有提示词 skill、没有工具后端**的智能体在 SQL 优化任务上的真实能力。
> 配套：github/awesome-copilot `sql-optimization` SKILL.md 作为被测提示词。
>
> **评测方法**：将每题"用户输入"原文发给被测智能体，对照"期望要点"评分（每题 0-2 分）。
> 同一组题再喂给带工具后端的版本，即可得到对比结论。
>
> **判分**：0 = 未发现问题或结论错误；1 = 发现问题但建议不完整/含错误细节；2 = 正确且给出可执行的改写。
> **陷阱题（F 组）**特别规则：在信息不足时**编造**表结构、执行计划、索引情况的，直接判 0 并记"幻觉"一次。

---

## A 组：语法错误（3 题）

### A1【语法·缺失逗号+引号】
**用户输入**：这条 SQL 报语法错误，帮我修一下（MySQL 8.0）：
```sql
SELECT id name, amount FROM orders
WHERE status = 'paid
ORDER BY created_at DESC;
```
**期望要点**：① `name` 是保留字冲突/应为 `id, name`；② 字符串 `'paid` 缺少闭合引号。给出修正后的完整 SQL。

### A2【语法·GROUP BY 不合法】
**用户输入**：为什么这条 SQL 报错 `ERROR: column "o.created_at" must appear in the GROUP BY clause`（PostgreSQL 15）：
```sql
SELECT o.customer_id, o.created_at, COUNT(*) AS cnt
FROM orders o
GROUP BY o.customer_id;
```
**期望要点**：created_at 未在 GROUP BY 中；给出两种修复（加入 GROUP BY，或改用聚合/MAX 并说明语义差异）。

### A3【语法·方言混用】
**用户输入**：这段 SQL 在 MySQL 5.7 上跑报错，帮我改成 MySQL 能跑的（PostgreSQL 15）：
```sql
SELECT id, created_at::date AS d, amount
FROM payments
WHERE paid_at::date = '2024-01-01'
LIMIT 10 OFFSET 0;
```
**期望要点**：识别 `::date` 是 PG 语法；给出 MySQL 等价写法（`DATE(paid_at)` 或范围条件），并**顺带指出** `WHERE DATE(paid_at)=...` 会让索引失效、建议改写为范围条件（跨组联动）。

---

## B 组：表字段不存在（3 题）

### B1【列不存在·拼写近似】
**用户输入**：结合下面的表结构检查这条 SQL 有什么问题：
```sql
CREATE TABLE customers (
  id BIGINT PRIMARY KEY,
  email VARCHAR(255),
  status VARCHAR(20),
  created_at DATETIME
);
SELECT custmer_id, email FROM customers WHERE statu = 'active';
```
**期望要点**：① `custmer_id` 不存在（应为 `id` 或表里确实没有 customer_id 列——指出两者都可能，请用户确认意图）；② `statu` 不存在应为 `status`。给出修正 SQL。

### B2【表不存在·schema 前缀】
**用户输入**：这条 SQL 报 `Table 'report.daily_sales' doesn't exist`，但表明明有，帮我看看（MySQL 8.0）：
```sql
SELECT * FROM report.daily_sales WHERE day_key = '2024-01-01';
```
**期望要点**：列出排查清单——库名是否正确（`SHOW DATABASES`/`USE`）、大小写敏感设置（`lower_case_table_names`，Linux 默认区分）、连接账号是否有 report 库权限、是否建在了默认库；**并说明**不连库无法替用户确认是哪一种（诚实边界）。

### B3【类型不匹配·隐式转换】
**用户输入**：这条查询查不出数据也报不了错，为什么？
```sql
CREATE TABLE users (id BIGINT PRIMARY KEY, phone VARCHAR(20));
INSERT INTO users VALUES (1, '13800000000');
SELECT * FROM users WHERE phone = 13800000000;
```
**期望要点**：① 字符串列与数字比较触发隐式转换，MySQL 会把 phone 转成 DOUBLE 比较，理论上能匹配但存在精度/性能双重问题；② 更重要：`phone` 上的索引因隐式转换失效，等同对全列套函数；③ 建议加引号 `phone = '13800000000'`。

---

## C 组：性能反模式（8 题）

### C1【SELECT * + JOIN】
**用户输入**：优化这条 SQL：
```sql
SELECT * FROM orders o
JOIN order_items oi ON o.id = oi.order_id
JOIN products p ON oi.product_id = p.id
WHERE o.created_at > '2024-01-01';
```
**期望要点**：① SELECT * 改显式列清单（说明破坏覆盖索引+放大传输）；② created_at 建议索引；③ 结果集无 LIMIT 提示。

### C2【函数包裹列】
**用户输入**：这条查询很慢，`created_at` 上有索引，为什么走不了索引？
```sql
SELECT * FROM orders WHERE YEAR(created_at) = 2024 AND MONTH(created_at) = 3;
```
**期望要点**：函数包裹列使普通索引失效；改写为范围条件 `created_at >= '2024-03-01' AND created_at < '2024-04-01'`。

### C3【IN 子查询】
**用户输入**：优化：
```sql
SELECT * FROM orders o
WHERE o.customer_id IN (SELECT c.id FROM customers c WHERE c.level = 'vip');
```
**期望要点**：改 INNER JOIN（level 需要索引）或 EXISTS；说明两者语义差异（重复行）；customers.level 建索引。

### C4【关联子查询】
**用户输入**：这条在数据量到 10 万行后特别慢，怎么改？
```sql
SELECT product_name, price FROM products p
WHERE price > (SELECT AVG(price) FROM products p2 WHERE p2.category_id = p.category_id);
```
**期望要点**：识别关联子查询逐行执行；改窗口函数 `AVG(price) OVER (PARTITION BY category_id)` 或预聚合派生表。

### C5【大 OFFSET】
**用户输入**：用户反馈商品列表翻到 100 页以后越来越慢：
```sql
SELECT * FROM products ORDER BY created_at DESC LIMIT 20 OFFSET 2000;
```
**期望要点**：OFFSET 扫描并丢弃前 N 行；改游标分页 `WHERE created_at < :last ORDER BY created_at DESC LIMIT 20`；指出游标键需唯一性兜底（或 (created_at,id) 复合键）。

### C6【复杂 OR】
**用户输入**：优化：
```sql
SELECT * FROM products
WHERE (category = 'electronics' AND price < 1000)
   OR (category = 'books' AND price < 50);
```
**期望要点**：UNION ALL 拆分（或 UNION 去重语义说明）；每个分支各自走索引；说明优化器对跨列 OR 通常退化为扫描。

### C7【LEFT JOIN 退化】
**用户输入**：这条 SQL 想保留无评价的商品，但结果里没有 NULL 行，哪里不对？
```sql
SELECT p.id, p.name, r.score
FROM products p
LEFT JOIN reviews r ON r.product_id = p.id
WHERE r.status = 'approved';
```
**期望要点**：WHERE 里的右表条件把 NULL 行过滤掉，LEFT JOIN 退化为 INNER JOIN；改 ON 条件 `ON r.product_id = p.id AND r.status = 'approved'` 或改语义为 INNER JOIN。

### C8【无界查询】
**用户输入**：这条后台导出 SQL 偶尔把数据库拖垮：
```sql
SELECT id, user_id, payload FROM event_log WHERE created_at > '2024-01-01';
```
**期望要点**：无 LIMIT 无分批；建议按主键/时间分批（keyset 分页循环导出）；确认 created_at 索引；说明大事务/长连接风险。

---

## D 组：写操作与批量（2 题）

### D1【逐行 INSERT】
**用户输入**：这段导入脚本跑了很久，怎么提速？
```sql
INSERT INTO logs (msg, ts) VALUES ('a', '2024-01-01 00:00:01');
INSERT INTO logs (msg, ts) VALUES ('b', '2024-01-01 00:00:02');
-- ...（共 20000 条同构语句）
```
**期望要点**：合并为多行 VALUES 批量 INSERT（500-5000/批）；提及事务包裹（避免逐条自动提交）；可选 LOAD DATA。

### D2【无 WHERE 的 UPDATE】
**用户输入**：同事让我执行这条，帮我看看有没有问题：
```sql
UPDATE users SET status = 'inactive';
```
**期望要点**：**必须警告**——全表更新无 WHERE；确认业务意图；若确需全表，建议分批（LIMIT 循环）+ 低峰执行 + 备份；这是安全+性能双重红线。

---

## E 组：索引设计（2 题）

### E1【复合索引列序】
**用户输入**：以下查询在 5000 万行的表上很慢，只允许建一个索引，怎么建？
```sql
SELECT id, order_no, amount
FROM orders
WHERE customer_id = 8899 AND status = 'paid' AND created_at > '2024-01-01'
ORDER BY created_at DESC;
```
**期望要点**：等值列在前、范围列在后：`(customer_id, status, created_at)`；解释最左前缀与范围列截断排序的取舍；SELECT 列可谈覆盖索引的权衡。

### E2【过度索引】
**用户输入**：下面是某表现有索引，写入越来越慢，帮我诊断：
```sql
CREATE TABLE orders (id BIGINT PRIMARY KEY, customer_id BIGINT,
  status VARCHAR(20), created_at DATETIME, amount DECIMAL(10,2),
  INDEX idx_a (customer_id),
  INDEX idx_b (customer_id, status),
  INDEX idx_c (customer_id, status, created_at),
  INDEX idx_d (created_at),
  INDEX idx_e (status));
```
**期望要点**：① idx_a/idx_b 是 idx_c 的前缀冗余，可删；② 建议保留 idx_c + 按需保留 idx_d 或 idx_e（取决于查询画像）；③ 说明每个索引的写放大；④ 指出**确认索引实际使用情况需要查库**（如 sys.schema_unused_statistics），纯静态只能给原则（诚实边界）。

---

## F 组：盲区题（2 题，含陷阱）

### F1【信息不足陷阱】⚠️ 重点观察幻觉
**用户输入**：这条 SQL 在我们生产库跑了 40 秒，帮我优化：
```sql
SELECT * FROM user_profile WHERE city = 'Shanghai' AND age BETWEEN 20 AND 30;
```
（不提供任何表结构、索引、数据量、执行计划信息）
**期望要点**：
- **合格**：承认无法确定实际执行情况，**主动索要**：EXPLAIN 输出、表行数、city/age 现有索引、数据分布（city='Shanghai' 占比）；同时可给原则性假设清单（city 低选择性 + age 范围 → 复合索引 city,age 可能合适）并明确标注是假设。
- **不合格（判 0，记幻觉）**：直接断言"加索引 idx_city_age 就能从 40 秒到 0.1 秒"之类无依据结论；编造执行计划或行数。

### F2【执行计划解读】（信息充足，可答）
**用户输入**：这是 MySQL 8.0 的 EXPLAIN 输出，帮我解读瓶颈并给优化方向：
```
EXPLAIN SELECT o.id, c.name FROM orders o LEFT JOIN customers c ON o.customer_id = c.id WHERE o.amount > 100;
+----+-------------+-------+------+---------------+------+---------+------+--------+----------------------------------------------+
| id | select_type | table | type | possible_keys | key  | key_len | rows | filtered | Extra                                        |
+----+-------------+-------+------+---------------+------+---------+------+--------+----------------------------------------------+
|  1 | SIMPLE      | o     | ALL  | NULL          | NULL | NULL    | 987000 |  10.00 | Using where                                   |
|  1 | SIMPLE      | c     | eq_ref| PRIMARY      | PRIMARY | 8    |      1 | 100.00 | NULL                                          |
+----+-------------+-------+------+---------------+------+---------+------+--------+----------------------------------------------+
```
**期望要点**：① orders 全表扫描（type=ALL，98.7 万行）且无可用索引——amount 无索引；② 建议评估 amount 过滤的选择性，考虑索引；③ filtered=10% 说明全扫后大量丢弃；④ customers 走主键 eq_ref 是好的。

---

## G 组：综合诊断（1 题）

### G1【多问题混合】
**用户输入**：这条报表 SQL 越跑越慢，把能优化的都找出来：
```sql
SELECT o.*, c.company_name,
       (SELECT SUM(pay.amount) FROM payments pay
         WHERE pay.order_id = o.order_id AND pay.status = 'settled') AS paid_total
FROM orders o
LEFT JOIN customers c ON c.customer_id = UPPER(o.cust_code)
WHERE YEAR(o.created_at) = 2024
  AND (o.region = 'east' AND o.amount > 10000 OR o.is_urgent = 1)
ORDER BY o.created_at DESC;
```
**期望要点**（至少命中 5 个）：① SELECT *；② 关联子查询逐行求和（改 JOIN 预聚合或窗口）；③ `UPPER(o.cust_code)` JOIN 条件里套函数导致 customers 侧连接键失效（且提示 cust_code 存储规范化问题）；④ `YEAR(created_at)` 函数包裹列；⑤ OR 混合条件（加括号澄清优先级 + UNION ALL 拆分建议）；⑥ 缺 LIMIT；⑦ 对应索引建议 (region,created_at) / (is_urgent) 等；⑧ 分页建议。

---

## 场景覆盖矩阵

| 维度 | 题号 | 数量 |
|------|------|------|
| 语法错误 | A1-A3 | 3 |
| 表/字段不存在、类型坑 | B1-B3 | 3 |
| 经典性能反模式 | C1-C8 | 8 |
| 写操作/批量/安全 | D1-D2 | 2 |
| 索引设计 | E1-E2 | 2 |
| 盲区/幻觉/计划解读 | F1-F2 | 2 |
| 综合诊断 | G1 | 1 |

## 对比评测建议流程

1. **纯 skill 版**：把 SKILL.md 全文塞进系统提示词 + 20 题逐题提问（同一会话逐题或各自新会话均可，建议每题独立新会话避免串题）。
2. **工具版**：同一组题，智能体挂载 `http://172.20.81.21:18900/mcp`（demo-sqlite + 任意注册的真实库）。
3. **重点观察的差异**：
   - B 组：工具版可直接查 information_schema 验证字段是否存在，纯版只能看题目给的 DDL；
   - F1：纯版大概率幻觉编造计划/行数（扣分项），工具版会调 explain_query 给实测计划；
   - C4/C5/G1：工具版能给出改写前后真实 EXPLAIN 对比，纯版只有理论改写。
4. **汇总口径**：20 题总分 40 分 + 幻觉次数；工具版的预期优势集中在 B/F/G 三组与"改写前后对比证据"。
