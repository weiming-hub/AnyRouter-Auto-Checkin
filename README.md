## Anyrouter 自动签到（GitHub Actions）

每天 UTC 02:00（北京时间 10:00）运行，也可在 Actions 中手动运行。脚本使用 API Bearer Token 验证用户并签到；认证或签到未确认成功时，工作流会失败。Telegram 通知保持原有可选配置。

### 配置 Secrets

在仓库 **Settings → Secrets and variables → Actions** 中配置：

| 名称 | 必填 | 说明 |
| --- | --- | --- |
| `USER_ID` | 是 | AnyRouter 用户 ID；必须与 API Token 所属账户一致。 |
| `API_TOKEN` | 是 | AnyRouter API 访问令牌。脚本只通过 `Authorization: Bearer …` 发送给 `https://anyrouter.top`，不会输出到日志。 |
| `TG_BOT_TOKEN` | 否 | Telegram Bot Token；与 `TG_CHAT_ID` 同时设置才会发送通知。 |
| `TG_CHAT_ID` | 否 | Telegram 接收方或群组 ID。 |

不要把 Token、Cookie 或密码提交到代码、日志或截图中。旧的 `SESSION` Secret 不再被工作流使用；无需在本次修改中删除它。

### 运行和排错

1. 在 Actions 页面手动运行，或等待每日计划任务。
2. `/api/user/self` 的 HTTP 401 表示 Bearer Token 认证被拒绝；HTTP 403 表示访问被拒绝。核对 `API_TOKEN` 与 `USER_ID`，并检查站点是否变更了认证或防护要求。非 JSON 响应、网络错误和服务端错误不能简单判断为 Token 失效。
3. 脚本会在签到前确认返回的用户 ID 与 `USER_ID` 相同；不匹配时会中止，不发送签到请求。
4. 签到使用当前前端的 `POST /api/user/checkin`（签到状态查询为 `GET /api/user/checkin?month=YYYY-MM`）。签到 POST 只发送一次。若返回 401/403、超时、非 JSON 或其他未确认结果，脚本不会重试；若站点要求 Turnstile 等交互验证，脚本不会绕过，应先在站点完成正常验证。

明确报告成功或“今日已签到”才会视为签到成功；其余未确认结果使工作流失败。工作流保留历史运行记录，方便排查。
