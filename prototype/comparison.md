# 运维案例问答原型比较

## 参考产品

- Glean Assistant 在回答中标注支持具体内容的来源，并提供出处预览。对话结果侧栏可以带着相同的搜索条件进入完整搜索页。 [Glean 引用说明](https://docs.glean.com/user-guide/assistant/glean-chat/glean-chat-citations/glean-citations) · [Glean 对话结果侧栏](https://docs.glean.com/release-notes/releases/2026-11-19-november-release#share-a-search-from-the-chat-side-panel)
- Azure Copilot 的运维排查流程先确定受影响的资源和问题范围，再按需要追问并提供下一步。 [Azure Copilot 排查流程](https://learn.microsoft.com/en-us/azure/copilot/troubleshooting-agent)
- Atlassian Rovo Search 在搜索结果页汇集多个来源，支持按范围筛选，也能在结果中给出有来源的答案。 [Rovo Search 官方文档](https://support.atlassian.com/rovo/docs/search/)

## 两套交互

| 方案 | 从哪里开始 | 用户如何核对依据 |
| --- | --- | --- |
| A 对话引导 | 用户直接说现象。问题有歧义时，先补足能区分适用范围的信息。 | 回答给出第一步和适用范围，点击对应小节查看案例摘要。 |
| B 检索核对 | 输入现象后先看候选案例，可按业务系统筛选。 | 在列表旁查看所选案例的适用范围、小节摘要和核对建议。 |

两版使用相同的演示问题和案例摘要。切换方案时带入当前问题，可比较同一句话在两套界面中的处理方式。用浏览器打开 [双方案原型](compare.html)。

## 走查重点

- 用「报表没数据」观察，新人更容易回答系统追问，还是从营收和二供两个候选中选出适用案例。
- 用「营收整张空表」观察，新人能否分清现有核对依据和定位原因所需的材料。
- 用「银行代扣失败」确认同一入口可以处理另一类问题，并能找到对应的案例章节。

评审确认 A 为新人默认入口。助手按需追问，并在当前对话内提供「查看相关案例」。用户可以借助候选的系统、版本和章节摘要核对适用情况，选定后带着原问题和已提供的信息继续。 [默认对话原型](index.html)
