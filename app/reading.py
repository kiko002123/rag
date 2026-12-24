"""Read-only task routing and evidence checks for the isolated workspace."""
import re
from uuid import uuid4
from src.kb.answer_guard import entity_source, trial_privileged
from src.kb.enrich import PRIVILEGED_REPLY
from src.kb.parsing.redaction import Redaction

MASK = Redaction.for_names([])
FOLLOW = re.compile(r"简单|简短|再说|展开|详细|没懂|不明白|没明白|解释|继续|上面|刚才|通俗|换个|第.{1,4}[条点步]|三句话|精简")
DOC = re.compile(r"全文|这篇|本文|本篇|这份文|此文|当前文档|第.{1,5}[章节]|文中")
READ = re.compile(r"总结|概括|摘要|提取|归纳|整理|适用情况|简述|文档|文章|讲了|写了|有哪些|分析原因|原因分析|注意事项|风险|原因是什么|为什么|背景|主要内容|如何理解|翻译|重点|大意|提炼|清单|讲讲")
INTERNAL = re.compile(r"我[司们]|公司|内部|现场|客户|生产环境|案例|知识库|服务器地址|工单|报表|故障|异常|报错|失败|怎么[处理查]|怎么办|无法|排[查障]|不正常|我们|账号|密码|项目|本地|咱们")
CONCEPT = re.compile(r"是什么|什么是|区别|原理|概念|介绍|定义|解释|什么意思|了解|干什么|差别|作用|科普|翻译|你好|怎么理解|如何理解|优缺点|对比|讲讲|为什么|有何不同|如何工作|关系|缩写|全称|知道.{1,20}吗|^what (?:is|are)",re.I)


def sensitive(value):
    return bool(MASK.mask(value)[1] or re.search(r"sk-[a-zA-Z0-9_-]{12,}",value))


def route(question,document,mode,previous=""):
    q=question.strip()
    if trial_privileged(q):
        return "kb"
    if document:
        if DOC.search(q) or READ.search(q) or FOLLOW.search(q) or CONCEPT.search(q):
            return "read"
        return "kb" if INTERNAL.search(q) or re.search("处理|核对|哪里查|正常|不对",q) else "read"
    if DOC.search(q) or re.search(r"文档总结|总结文档",q):
        return "choose"
    if mode=="strict":
        return "kb"
    if re.fullmatch(r"(?:你好啊?|您好|嗨|hi|hello|谢谢|你是谁|你能做什么|你可以做什么)[！!？?。~ ]*",q,re.I):
        return "hello"
    if INTERNAL.search(q):
        return "kb"
    if previous=="general" and (FOLLOW.search(q) or re.search("那|还有|比如|举例|举个|例子|说说",q)):
        return "general"
    if previous=="kb" and FOLLOW.search(q):
        return "explain"
    return "general" if CONCEPT.search(q) else "kb"


def sections(book):
    heading="正文"
    units=[]
    for p in book["segments"]:
        value=p["md"].strip()
        if p["kind"]=="heading":
            heading=value.lstrip("# ").strip()
            if sensitive(heading) or trial_privileged(heading):
                heading="正文"
            continue
        if p["kind"] in {"image","restricted"} or not value or PRIVILEGED_REPLY in value:
            continue
        if sensitive(value) or trial_privileged(value):
            continue
        for start in range(0,len(value),3000):
            units.append(dict(doc=book["document_id"],version=book["version"],title=book["title"],
                section=heading,text=value[start:start+3000],block_start=p["position"],block_end=p["end"],
                chunk_id="part-"+str(len(units)+1)))
    return units


def batches(units,limit=12000):
    group=[]
    size=0
    for i,u in enumerate(units,1):
        cost=len(u["text"])+len(u["section"])+24
        if group and size+cost>limit:
            yield group
            group,size=[],0
        group.append([i,u["section"],u["text"]])
        size+=cost
    if group:
        yield group


def validate(text,ids,units,messages):
    if not isinstance(text,str) or not text.strip() or len(text)>1800 or sensitive(text) or trial_privileged(text):
        return False
    if not isinstance(ids,list) or not ids or any(type(i)!=int or i<1 or i>len(units) for i in ids):
        return False
    evidence=[units[i-1]["section"]+"\n"+units[i-1]["text"] for i in ids]
    return entity_source(text,evidence,messages)!="unsupported"


def response(kind,message="",refs=None,points=None):
    return dict(status="information",route=kind,answer_id=str(uuid4()),message=message,
                candidates=refs or [],points=points or [],checks=[],missing_information=[],options=[])


def extract(units,query):
    selected=[]
    scored=sorted(units,key=lambda u: -sum(w in u["section"] for w in ("原因","步骤","风险","现象","分析") if w in query))
    for u in scored:
        if not any(r["section"]==u["section"] for r in selected):
            selected.append(u)
        if len(selected)==5:
            break
    return response("extract","暂时无法生成可核验的总结。以下是原文摘录。" if selected else
                    "没有可用于总结的已审核正文，请核对原文或联系文档负责人。",selected,
                    [dict(text=x["text"][:200],ids=[x["chunk_id"]]) for x in selected])

