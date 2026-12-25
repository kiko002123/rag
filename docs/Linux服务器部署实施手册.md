# 知序 Linux 服务器部署实施手册

部署 B1.6 时先选模式。全新服务器使用独立模式，启动 API、Worker、PostgreSQL 16 + pgvector、MinIO。已建 aiops_rag 且已配置 MinIO 的服务器使用复用模式。两个模式均由 API 提供 Vue 静态页面，后台进程本地执行 OCR，不需要额外的向量库或消息队列。

## 1. 准备环境

建议 Linux x86_64、4 核、8 GiB 内存起步，为图片、向量版本和备份预留磁盘。按发行版安装 Docker Engine 和 Compose v2 插件。测试机使用 Docker 26.1.3、Compose v2.27.0。需要 Bash、curl、tar、sha256sum。安装者要能运行 Docker。源码构建还需访问 Node、Python、Debian 与依赖包源。隔离服务器可从可信构建机导入预先构建的镜像。

```bash
docker version
docker compose version
docker info >/dev/null
df -h .
cd deploy/compose
umask 077
cp -n .env.example .env
chmod 600 .env
vi .env
```

以上从解压后的仓库根目录开始。使用 UTF-8、LF 换行，保留目录层级。已有 .env 时核对配置，不要覆盖。按[配置说明](系统配置参数说明.md)填写提供方凭据及向量端点。当前单实例所有普通成员能阅读已发布知识，默认自主注册。只开放本地回环，不开放公网。

## 2. 独立部署

### 推荐使用随附的 Linux amd64 离线镜像

将 offline.tar.gz 和 offline.tar.gz.sha256 放在同一目录。这里的离线仅指安装时不需要下载镜像及程序依赖，向量化和回答仍需访问获批的模型服务。先完成第 1 节，在 deploy/compose 下执行，替换第一行路径。

```bash
bundle=/absolute/path/to/images
(cd "$bundle" && sha256sum -c offline.tar.gz.sha256) || exit 1
docker load -i "$bundle/offline.tar.gz"
sed -i 's/^IMAGE=.*/IMAGE=zhixu:offline/' .env
export COMPOSE_PROJECT_NAME=zhixu
NO_BUILD=1 bash install.sh
bash healthcheck.sh
```

离线模式不要再次执行在线构建。更新时先备份，为原镜像保留独立标签，再加载新镜像并以 NO_BUILD=1 重装。复用模式也可使用此镜像，仅修改 IMAGE 并跳过 docker build。

### 可选的在线构建

在新的目录和独立项目名下执行，后续运维也要沿用同一项目名。不要复用其他项目的数据库卷。

```bash
export COMPOSE_PROJECT_NAME=zhixu
bash install.sh
bash healthcheck.sh
docker compose ps
```

脚本构建前端和运行镜像，生成随机服务密码、初始化凭据、受限配置文件，启动四个容器并创建私有对象桶。已有同名镜像时可执行 `NO_BUILD=1 bash install.sh`。首次初始化仅对空卷执行。成功应显示 API 健康，状态中 setup 为 true，未登录书库请求为 401。只有启动成功后才继续。

在操作电脑开启 SSH 转发，替换运维账号和主机。保持连接。

```bash
ssh -N -L 127.0.0.1:18094:127.0.0.1:18094 operator@HOST
```

首次安装人员在受限终端读取服务器 deploy/compose/setup.url，复制完整地址到本机浏览器，创建管理员。该地址仅供首次使用，禁止粘贴到聊天、工单或版本库。完成后日常使用 [本机页面](http://127.0.0.1:18094/)。不要直接公开数据库、MinIO 或管理端口。开放企业内网前单独确认 TLS、受信主机、反向代理和注册范围。

## 3. 复用现有 PostgreSQL 和 MinIO

Linux 主机网络模式。仅对已获授权的独立 aiops_rag 库操作，沿用专用 aiops_rag_app 角色。事先备份，检查 vector 扩展和连接余量。已有 B1.5 库无需重建表。核对下列条件，任何一项不满足先停止切换。

- 001 至 005 迁移已落库，包括 kb_reading、kb_edition、ws_config。kb_source 中目标来源已启用。已存在管理员或一次性初始化摘要。空库优先使用独立模式。
- 使用同一配置的 MinIO 私有桶已存在，应用账号可在该桶读写对象。配置及 pgpass 放在当前目录 private，目录权限 700，文件权限 600。
- 镜像需提前准备。已有独立镜像可以复用，或在此目录运行下列构建命令。单独维护复用模式配置，不能运行独立安装脚本覆盖外部存储参数。

```bash
docker build -t zhixu:b16 -f Dockerfile ../..
export COMPOSE_PROJECT_NAME=zhixu-external
export COMPOSE_FILE=docker-compose.external.yml
docker compose config --quiet
docker compose up -d api
bash healthcheck.sh
```

原服务仍在线时先使用备用端口。验证新 API 后等待旧队列空闲，停止旧 Worker 与旧 API，改回正式端口，再运行 `docker compose up -d`。同一来源只能有一个 Worker。复用模式不得使用独立模式的卷备份和恢复脚本。

本次测试机每个来源各有目录 /opt/aiops-b16/demo 和 /opt/aiops-b16/synthetic，其中 docker-compose.yml 为复用模板，项目名分别是 b16-demo 和 b16-synthetic。运维时进入对应目录执行 `docker compose -p b16-demo ps` 或相应的合成项目命令。保持原数据库连接上限。

## 4. 交付验证

1. 新建普通账号，确认无法访问成员管理或上传。用管理员验证注册策略。
2. 上传一份不含真实内容的 Markdown。查看解析结果、发布确认和文档阅读，确认回答可回到引用章节。实际发布会调用向量模型，须使用有权外发的合成材料。
3. 上传相同文件应跳过。替换同路径应停在复核。查后台任务，验证草稿不参与检索。
4. 维护窗口重建应用容器，检查已发布文档和图片仍可读取。完成一次独立恢复后方可将备份列为可用。
5. 健康检查不覆盖模型账单、业务质量和验收。参阅[备份恢复](数据备份与恢复手册.md)与[故障排查](常见部署问题排查手册.md)。

本次实测使用现有 Linux 依赖镜像和本地构建的前端组装应用镜像，独立项目从空卷安装，复用模式接入试用环境。测试机在线构建遇到 pip 包索引解析失败，后续基础镜像代理返回 403，未跑通从公共源全新构建。建议使用已验证的离线镜像。
