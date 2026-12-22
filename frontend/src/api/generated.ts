export interface paths {
    "/api/v1/artifacts/{artifact_id}/content": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Artifact Content
         * @description 按登记形态读产物（spec §10、#222 §7）。
         *
         *     文本产物回纯文本（1 MiB 上限），媒体产物回字节并支持单段 Range——形态来自
         *     ``workbench_store`` 的登记表，这里不认文件名。``artifact_id`` 是
         *     ``<session_id>/<产物名>``：两边都可能含斜杠（``<主题>/GEN00N`` +
         *     ``segments/shot-01.md``），切分按登记表的最长合法后缀走，``:path`` 沿用会话
         *     路由的口径。越界与不存在一律 404 ``artifact_not_found``。
         */
        get: operations["get_artifact_content_api_v1_artifacts__artifact_id__content_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        /**
         * Head Artifact Content
         * @description 探测产物：与 GET 同头、无体（#222 §6.2 的 HEAD 一格同样适用于成片）。
         */
        head: operations["head_artifact_content_api_v1_artifacts__artifact_id__content_head"];
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/token": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Auth Token */
        get: operations["get_auth_token_api_v1_auth_token_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/canvas-presets": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Canvas Presets
         * @description 比例档与兜底画布（只读：不建会话、不落盘）。
         *
         *     数据**现取** ``generation`` 与 ``director.pack`` 的常量：这张表是 CLI 向导与请求
         *     【画布】块的同一份真源，投影一份字面量就等于开了第二处口径。
         */
        get: operations["list_canvas_presets_api_v1_canvas_presets_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/clarification-questions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Clarification Questions
         * @description 按主题现生成起步澄清问题（只读，不建会话、不落盘）。
         *
         *     上限 <= 0 时**连模型都不建**：关闭澄清的路由不该为一次跳过付客户端构造代价，
         *     这条也由 ``clarification.generate_clarifying_questions`` 自己再守一道
         *     （``limit <= 0`` 直接返回空列表）。
         */
        get: operations["list_clarification_questions_api_v1_clarification_questions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/diagnostics/bundle": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Diagnostics Bundle
         * @description 导出诊断包（``application/zip`` + ``attachment``，spec §8.2）。
         */
        get: operations["get_diagnostics_bundle_api_v1_diagnostics_bundle_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/health": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Health */
        get: operations["get_health_api_v1_health_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/media/{asset_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Media
         * @description 读素材字节；``Range`` 只支持单段（#222 §6.2）。
         */
        get: operations["get_media_api_v1_media__asset_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        /**
         * Head Media
         * @description 探测素材：头与 GET 一致、无体；供播放器决定要不要发 Range。
         */
        head: operations["head_media_api_v1_media__asset_id__head"];
        patch?: never;
        trace?: never;
    };
    "/api/v1/pipeline-nodes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Pipeline Nodes
         * @description 节点清单（只读：现取链常量与标签表，不建会话、不落盘）。
         */
        get: operations["list_pipeline_nodes_api_v1_pipeline_nodes_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/ref-capacity": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Ref Capacity
         * @description 容量四档（只读：现取 ``ref_capacity`` 常量，不建会话、不落盘）。
         */
        get: operations["get_ref_capacity_api_v1_ref_capacity_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/route-capabilities": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Route Capabilities
         * @description 九行路线能力表（只读：现取 ``all_route_capabilities()``，不建会话、不落盘）。
         */
        get: operations["list_route_capabilities_api_v1_route_capabilities_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** List Sessions */
        get: operations["list_sessions_api_v1_sessions_get"];
        put?: never;
        /** Create Session */
        post: operations["create_session_api_v1_sessions_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Session */
        get: operations["get_session_api_v1_sessions__session_id__get"];
        put?: never;
        post?: never;
        /**
         * Delete Session
         * @description 删掉整个会话目录（#389 / spec #388 会话删除）。
         *
         *     注册在详情 GET 之后、与详情同路径：``{session_id:path}`` 同样吞斜杠，但方法
         *     不同（DELETE），且 ``/jobs`` 等子路由只注册了 POST/GET，不会被本端点吞掉。
         *     同步端点（普通 ``def``）走 FastAPI 线程池，可直接拿存储层线程锁——删除的
         *     「查状态 + 删目录」与 ``advance`` 写 running 在同一把会话锁内，任一边先动手
         *     另一边必失败，不另造路由器层锁（#389 并发 AC）。成功 204 空体；不写事件、
         *     不留登记（spec 明示），鉴权继承中间件、不进豁免面。
         */
        delete: operations["delete_session_api_v1_sessions__session_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/action-items": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Action Items
         * @description 会话的全部待办（含已决议的）：创建与决议成对可查，前端不必自己攒。
         */
        get: operations["list_action_items_api_v1_sessions__session_id__action_items_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/action-items/{item_id}/resolve": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Resolve Action Item
         * @description 提交人工决定：主流路线（base 三档与导演台四模式）的阶段 1 检查点
         *     （``mainstream_shot_review``／``mainstream_prompt_review``）``approve`` 续段、
         *     ``revise`` 按点名镜定向返工或单帧重出；ref 的 ``stage1_review`` ``approve``
         *     转素材循环、``revise`` 从声明层次重跑阶段 1（旧会话 ``stage1_review`` 批准走
         *     阶段 2 是 legacy 兼容 #445）。
         *
         *     其余人工待办复用同一个端点、靠 body 分型（D4 §9）：带 ``frames`` 即帧提交
         *     （legacy #445：现行八路线无生产者，只服务旧 base 帧链会话已挂的 pending 卡）；
         *     段视频（``video_asset_id``，D6 §8）、素材图（``asset_id``，D7 §6.3）与导演台
         *     开场首帧（``decision=submit_start_image`` + ``start_asset_id``，D8 §7.1）同理。
         *     kind 与载荷错配一律 422（``frame_invalid`` / ``segment_video_invalid`` /
         *     ``asset_image_invalid``）。
         *
         *     状态判定与「决议 + 起任务」的原子性都在 ``JobRunner.resolve`` 的会话临界区里，
         *     这里只把请求体归一成内部词汇，不先查一遍状态（两处判据会在并发下各说各话）。
         */
        post: operations["resolve_action_item_api_v1_sessions__session_id__action_items__item_id__resolve_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/artifacts": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Artifacts
         * @description 会话的产物清单：与详情里的 ``artifacts`` 同一份来源（目录现扫）。
         */
        get: operations["list_artifacts_api_v1_sessions__session_id__artifacts_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/assets": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Assets
         * @description 会话的素材清单：与详情里的 ``assets`` 同一份来源（目录现扫，无登记表）。
         */
        get: operations["list_assets_api_v1_sessions__session_id__assets_get"];
        put?: never;
        /**
         * Upload Asset
         * @description 收一份素材：边写边判超限、按字节定类型、按内容哈希去重（#222 §5）。
         *
         *     上传**不改会话状态、不产生事件**（D3-AC13）：素材是不可变的旁挂资源，与运行中的
         *     任务并行安全。
         */
        post: operations["upload_asset_api_v1_sessions__session_id__assets_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/assets/{asset_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete Asset
         * @description 删掉一条参考素材登记与它的正本（D7 spec §4.2）。
         *
         *     spec §4.2 要求「循环开始前可删素材」，§12 又写「不新增端点」——两句话冲突，
         *     用户 2026-11-13 裁定**新增删除端点**。``asset_id`` 与 ``GET /api/v1/media/…``
         *     同形（``<会话标识>/<16 位内容哈希>``），归属校验在存储层：不属于本会话与不存在
         *     同码 404，不给出探测他会话素材的 oracle。
         *
         *     成功回 204 空体；**不发事件**（素材增删仍不是事件，D3-AC13）。
         */
        delete: operations["delete_asset_api_v1_sessions__session_id__assets__asset_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/assets/{asset_id}/reopen": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reopen Asset
         * @description 把一件已定稿的参考素材打回：退回未定稿、按这一件重挂待办（#282）。
         *
         *     #279 只说「换一张图限定在循环内（同一件重开、该行退回未定稿）」，没给触发形状；
         *     与上面的换段端点同构。**循环结束之后不开这个口**：注入卡与段内子集都在下游用掉了
         *     那份台账快照，改它属于另一个粗动作（spec「Out of Scope」）。只对 ref——导演台
         *     r2v 的循环外换图走 #434 的素材替换端点，不走这里的打回重交。
         *
         *     状态判定与落盘在 ``JobRunner.reopen_asset`` 的会话临界区里完成，这里不先查一遍
         *     状态——两处判据会在并发下各说各话。
         */
        post: operations["reopen_asset_api_v1_sessions__session_id__assets__asset_id__reopen_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/assets/{asset_id}/replace": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Replace Director Asset
         * @description 把一件已定稿的 r2v 参考素材换成新正本，只废引用它的段（#434）。
         *
         *     与上面的 ``reopen``（循环内换图，#282）分码、分入口：替换是循环**之外**
         *     的粗动作——改台账正本、按子集反查废引用段、强制重打导演包；混进一个
         *     端点会让前端分不清「重交一张图」与「换了正本、废了几段」。响应体是替换
         *     作业的摘要；替换失败的原因在 job 详情里（已落台账的新正本不回滚，废段
         *     可由下一次推进补写）。
         *
         *     准入判据与落盘顺序在 ``JobRunner.replace_director_asset`` 的锁内判定，
         *     这里不先查一遍状态——两处判据会在并发下各说各话。
         */
        post: operations["replace_director_asset_api_v1_sessions__session_id__assets__asset_id__replace_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/director/image-swap": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Replace Director Image
         * @description 把 fl2v 或 i2v 的某个帧槽换成新图，按对应档半径作废词文件（#431／#429）。
         *
         *     与上面的素材替换（``/assets/{id}/replace``）分码、分入口：素材替换改台账正本
         *     并废引用段，这里改帧槽图片并按帧槽半径废段词——混进一个端点会让前端分不清
         *     「换了正本」与「换了帧槽画面」。五档共用一个端点、一个 ``slot`` 参数：半径判据
         *     （``cascade.fl2v_image_swap_*``／``cascade.i2v_image_swap_*``）与执行体
         *     （``_execute_image_swap``）都只住一处，开五个端点就是同一条纪律的五份副本。
         *     响应体是替换作业的摘要；替换失败的原因在 job 详情里（已落盘的新图不回滚，
         *     废段可由下一次推进补写）。
         *
         *     准入判据与落盘顺序在 ``JobRunner.replace_director_image`` 的锁内判定，这里
         *     不先查一遍状态——两处判据会在并发下各说各话。
         */
        post: operations["replace_director_image_api_v1_sessions__session_id__director_image_swap_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/events": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Stream Events
         * @description 订阅会话事件流。
         *
         *     **快照优先**（spec §8）：先 ``GET /api/v1/sessions/{session_id}`` 拿快照，再订阅
         *     本流；补不上缺口时按响应头的 ``X-Resync-Required`` 重取快照。
         */
        get: operations["stream_events_api_v1_sessions__session_id__events_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/jobs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Start Job
         * @description 起一次 ``advance``：202 返回任务对象，执行在后台任务里。
         *
         *     闸门与单写入者判定在 ``JobRunner.advance`` 的会话临界区里完成；这里不再判一遍，
         *     否则「先查后写」的两处判据会在并发下各说各话（D2-AC3）。
         *
         *     带 ``retry_from``（#417）即「从此节点重试」：已完成节点不重跑，落点不在
         *     所选链上回 409 ``retry_node_not_in_chain`` 而不产生任务。不带 body 与带
         *     空 body 都是普通推进，行为与本票之前逐字一致。
         */
        post: operations["start_job_api_v1_sessions__session_id__jobs_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/jobs/{job_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Job */
        get: operations["get_job_api_v1_sessions__session_id__jobs__job_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/jobs/{job_id}/cancel": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Cancel Job
         * @description 请求取消：只打标记，任务在当前节点跑完后才停（**不承诺立即停止**）。
         */
        post: operations["cancel_job_api_v1_sessions__session_id__jobs__job_id__cancel_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/segments/{index}/reopen": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reopen Segment
         * @description 把一条**已通过**的段打回，重建下一步（D7 §5.5 / #258；D8 §11 / #265）。
         *
         *     spec §12 原本写「不新增端点」，用户 2026-11-13 裁定新增这条段级端点。两条新路线
         *     语义不同构：ref 空 ``feedback`` 只换本段视频（段词与段内参考素材子集不动，重交后
         *     重过双闸门）；导演台空 ``feedback`` 是**级联**——第 N..末段的通过行作废（i2v 只
         *     回滚本段，#384）、插件段缓存与旧末帧派生件一并删除，段状态回到 ``pending``，按需
         *     词由随后起的段 job 重生成，所以这次没有待办可返回（``null``）。base 会话两档都
         *     回 409 ``segment_resubmit_unsupported``（中间段换掉会断掉下一段的帧锚，ADR 0023）；
         *     未通过的段回 409 ``segment_not_passed``；级联路径越界回 400
         *     ``cache_out_of_root`` 且一个文件都没删。
         *
         *     带意见（``feedback`` 非空）是同一端点的第二条走法，对导演台（#397）与 ref
         *     （#425）开放：响应体是改词 job 的摘要（同步起 job 不等改词跑完）。导演台按
         *     「改词→重打包→记账→作废→删缓存」走；ref 起 ``ref_rewrite`` 任务，只换段词画面
         *     正文（``detailed_description``，其余保留面经 ``assert_ref_rewrite_preserved``
         *     强制断言），成功后才只废本段视频并挂新 ``segment_video`` 待办（不级联）。改词
         *     job 失败时段仍 ``passed``（ref 段词保持原样），失败原因在 job 详情里，可重新提交
         *     意见——请求本身仍是 200，因为「已受理」与「改词成功」是两件事，混成一个码会让
         *     前端把受理失败和改词失败画成同一个状态。
         *
         *     状态判定与落盘在 ``JobRunner.reopen_segment`` 的会话临界区里完成，这里不先查
         *     一遍状态——两处判据会在并发下各说各话。
         */
        post: operations["reopen_segment_api_v1_sessions__session_id__segments__index__reopen_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/settings": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Settings
         * @description 四份配置读回原文：固定顺序、单份缺失不影响其余三份（#390 AC）。
         */
        get: operations["get_settings_api_v1_settings_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/settings/{name}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        /**
         * Put Settings
         * @description 白名单四份之一的校验后写入：版本保护、排除字段回滚、覆盖备份、原子写。
         *
         *     检查顺序（越权假设，见模块 docstring）：404 → 413 → 409 → 422（回滚结构
         *     问题同样 422）→ 507 备份失败。版本比对、校验、回滚、备份、写入全程在同一把
         *     同文件进程内锁内串行化——锁外先查后写的窗口正是「同版本双发双成功」的来源。
         */
        put: operations["put_settings_api_v1_settings__name__put"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /** ActionItemOut */
        ActionItemOut: {
            /** Asset Index */
            asset_index?: number | null;
            /**
             * Created At
             * @default
             */
            created_at: string;
            /** Decision */
            decision?: string | null;
            /** End Asset Id */
            end_asset_id?: string | null;
            /** Item Id */
            item_id: string;
            /** Kind */
            kind: string;
            /** Pack Asset Id */
            pack_asset_id?: string | null;
            proofread?: components["schemas"]["ProofreadConclusionOut"] | null;
            /**
             * Reason
             * @default
             */
            reason: string;
            /**
             * Resolved At
             * @default
             */
            resolved_at: string;
            /** Restore Available */
            restore_available?: boolean | null;
            /** Restore Diff */
            restore_diff?: string | null;
            /** Revisions */
            revisions?: components["schemas"]["RevisionOut"][];
            /** Segment Index */
            segment_index?: number | null;
            /** Start Asset Id */
            start_asset_id?: string | null;
            /** Status */
            status: string;
            /** Video Asset Id */
            video_asset_id?: string | null;
            /** Vision Model */
            vision_model?: string | null;
        };
        /**
         * ActionItemResolve
         * @description 决议载荷（spec §7 / D4 §9 / D6 §8 / D7 §6.3 / D8 §7.1）。
         *
         *     各类人工待办各收一种载荷（现行八路线与旧会话兼容读共用同一个入口）：
         *     - ``stage1_review`` 收 ``decision``（approve/revise，revise 带 ``revisions``）：
         *       现行只剩 ref 的阶段 1 审查与设计级修订；旧会话兼容读（legacy #445 核查）；
         *     - ``mainstream_shot_review`` / ``mainstream_prompt_review``（#407）收
         *       ``decision``（approve/revise，revise 带 ``revisions``）：现行主流路线
         *       （base 三档与导演台四模式）的阶段 1 两张检查点；approve 先复核已落盘 QC
         *       报告，有阻断项回 422 ``qc_blocked``；
         *     - ``frame_submission`` 收 ``frames``：legacy（#445 核查）——现行八路线无生产者，
         *       只服务旧 base 帧链会话已挂的 pending 卡；
         *     - ``segment_video`` 收 ``video_asset_id``（本段视频素材）；
         *     - ``asset_image`` 收 ``asset_id``（这一件资产图的生成结果，普通素材上传得到），
         *       或 ``decision="abandon_asset"`` 放弃这一件（#282：模型怎么都画不出来时的出口），
         *       或 ``decision="reword_reroll"`` / ``"reroll"``（#288 校对不通过的两条出路：前者是
         *       默认的加法改词——独立作业跑；后者是原词再掷，只重开卡片），
         *       或 ``decision="accept_image_facts"`` / ``"keep_description"``（#289 四选的另外
         *       两条：按图改文案只改素材画面事实、生图词不动，本件定稿；明知故犯保留原描述
         *       只并入补漏，本件定稿），
         *       或 ``decision="restore_prompt"``（#291：把被旧逻辑改坏的词恢复成阶段 1 原文，
         *       只在「无轮次账记录的差异」上被接受）；
         *     - ``asset_extra`` 收 ``decision="submit_extras"`` 与 ``asset_id``（补交的
         *       视频/音频里最后认可的那一件；文件本身走上传端点、带用户起的语义名登记），
         *       或 ``decision="no_extras"`` 明确「没有，就这样」（#284）；
         *     - ``director_start_image`` 收 ``decision="submit_start_image"`` 与
         *       ``start_asset_id``（必填）/``end_asset_id``（可选）/``confirm_aspect_mismatch``；
         *     - ``director_segment_tailframe``（#431）收 ``decision="submit_segment_tailframe"``
         *       与 ``asset_id``（该段新尾帧图，须为本会话已上传图片素材）／
         *       ``confirm_aspect_mismatch``（画幅超差时）——段尾帧图不在打包面里（包内由
         *       用户在导演台 UI 挂），项目侧收下的只是「换了哪一段的尾帧图」这一事实，
         *       服务端据此作废本段（并连带紧邻下一引导段）的段词与尾帧词。
         *
         *     kind 与载荷的错配由服务端判成 422（``frame_invalid`` / ``segment_video_invalid`` /
         *     ``asset_image_invalid``，不是 pydantic 的通用 422）。
         */
        ActionItemResolve: {
            /** Asset Id */
            asset_id?: string | null;
            /** Confirm Aspect Mismatch */
            confirm_aspect_mismatch?: boolean | null;
            /** Decision */
            decision?: ("approve" | "revise" | "submit_start_image" | "submit_segment_image" | "submit_segment_tailframe" | "submit_delivery" | "abandon_asset" | "submit_extras" | "no_extras" | "reword_reroll" | "reroll" | "accept_image_facts" | "keep_description" | "restore_prompt") | null;
            /** End Asset Id */
            end_asset_id?: string | null;
            frames?: components["schemas"]["FrameSelection"] | null;
            /** Pack Asset Id */
            pack_asset_id?: string | null;
            /** Revisions */
            revisions?: components["schemas"]["RevisionIn"][];
            /** Start Asset Id */
            start_asset_id?: string | null;
            /** Video Asset Id */
            video_asset_id?: string | null;
        };
        /** ArtifactInfo */
        ArtifactInfo: {
            /** Artifact Id */
            artifact_id: string;
            /** Bytes */
            bytes: number;
            /** Created At */
            created_at: string;
            /** Kind */
            kind: string;
            /** Name */
            name: string;
        };
        /**
         * Asset
         * @description 上传素材的对外形状（#222 §9）。``asset_id`` 与 ``artifact_id`` 同形：
         *     ``<session_id>/<sha256 前 16 位>``——路径参数按 ``{asset_id:path}`` 承接。
         *
         *     ``number`` 只有 ref 上传（台账登记）才有值（D7 §12「返回编号与类型」）；base
         *     上传与目录现扫（列表/详情）为 ``None``。``kind`` 始终是**嗅探类型**
         *     （image/video/audio），台账里的官方三型（picture/video/audio）在 ``brief.refs``。
         */
        Asset: {
            /** Asset Id */
            asset_id: string;
            /** Bytes */
            bytes: number;
            /** Created At */
            created_at: string;
            /** Kind */
            kind: string;
            /** Name */
            name: string;
            /** Number */
            number?: number | null;
        };
        /**
         * AssetReplaceIn
         * @description 素材替换载荷（#434）：``new_asset_id`` 是刚按普通素材上传的新正本标识。
         *
         *     先在上传端点拿新正本（不带语义名、普通素材），再带着它的 ``asset_id``
         *     走替换端点；``sha256`` 不由客户端带——服务端按盘上正本算 sha16 定位文件，
         *     台账里记的完整哈希取新正本边车／台账另一行，两种都只认盘上事实，不认请求体。
         */
        AssetReplaceIn: {
            /** New Asset Id */
            new_asset_id: string;
        };
        /**
         * AuthTokenResponse
         * @description 启动令牌资源：字段名即契约，前端据此缓存到内存。
         */
        AuthTokenResponse: {
            /** Token */
            token: string;
        };
        /** BriefOut */
        BriefOut: {
            /** Canvas Lines */
            canvas_lines?: string[];
            /** Canvases */
            canvases?: {
                [key: string]: number[];
            };
            /**
             * Clarifications
             * @default
             */
            clarifications: string;
            /**
             * Director Cache Name
             * @default
             */
            director_cache_name: string;
            /**
             * Director Continuity Mode
             * @default
             */
            director_continuity_mode: string;
            /**
             * Director Mode
             * @default
             */
            director_mode: string;
            /**
             * Director Node Id
             * @default
             */
            director_node_id: string;
            /**
             * Draft
             * @default
             */
            draft: string;
            /** Duration */
            duration: number;
            /** Language */
            language: string;
            /** Mode */
            mode: string;
            /** Plot */
            plot: string;
            /** Refs */
            refs?: components["schemas"]["RefOut"][];
            /** Style */
            style: string;
            /** Variant */
            variant: string;
            video_output?: components["schemas"]["VideoOutputOut"] | null;
        };
        /**
         * CanvasIn
         * @description 创建口的高层画布（#364 / spec #363）：一组宽高，**按路线解释**。
         *
         *     同一个字段在 ``ref`` 上落生图侧画布、在 ``director`` 上落成片画幅（对齐到插件
         *     网格）；解释发生在 ``_canvases_from_payload``，这里只做形状校验。宽高必须是
         *     正整数——0/负数不是「一个小画布」，而是漏填，让 pydantic 的通用 422 拦下。
         */
        CanvasIn: {
            /** Height */
            height: number;
            /** Width */
            width: number;
        };
        /**
         * CanvasPresetsOut
         * @description 比例档表 ＋ 向导会问的家族 ＋ 各生图模型的兜底画布 ＋ 插件网格对齐。
         *
         *     ``canvas_choice_families`` 是「哪几档会被问画布」（``CANVAS_CHOICE_FAMILIES``）：
         *     其余档没有选定值，直接回落 ``fallback_canvases`` 里自己那一行。前端用它决定
         *     选择器影响面，不在界面里硬编码家族名。
         *
         *     ``align`` 是导演台插件要求的画布网格（``director.pack.CANVAS_ALIGN``，32）：前端
         *     要在表单里**当场**说破「1920×1080 实际会跑 1920×1088」，而创建响应在提交之前
         *     拿不到。把这个数随档表下发，前端就不必自己写一份 32 的字面量（#363 复审 A4：
         *     那个字面量是同一事实的第二处口径，后端改网格时它不会跟着变）。
         */
        CanvasPresetsOut: {
            /** Align */
            align: number;
            /** Canvas Choice Families */
            canvas_choice_families: string[];
            /** Fallback Canvases */
            fallback_canvases: components["schemas"]["FallbackCanvasOut"][];
            /** Presets */
            presets: components["schemas"]["RatioPresetOut"][];
        };
        /**
         * CanvasSizeOut
         * @description 一档预设尺寸（像素宽高）。字段名与创建口的 ``canvas`` 同形，前端可直接回填。
         */
        CanvasSizeOut: {
            /** Height */
            height: number;
            /** Width */
            width: number;
        };
        /**
         * ClarificationPair
         * @description 一条澄清问答对（#338 / spec #332 E1）：问题原样回传、回答由用户填。
         *
         *     结构化成对提交而不是让前端拼 ``1. Q → A`` 文本：渲染只在后端
         *     （``clarification.render_clarification_block``），CLI 与工作台因此逐字同形。
         */
        ClarificationPair: {
            /** Answer */
            answer: string;
            /** Question */
            question: string;
        };
        /**
         * FallbackCanvasOut
         * @description 某生图模型未选画布时的兜底尺寸（``generation.IMAGE_PROFILE_DEFAULTS`` 的一行）。
         */
        FallbackCanvasOut: {
            /** Height */
            height: number;
            /** Label */
            label: string;
            /** Model */
            model: string;
            /** Width */
            width: number;
        };
        /**
         * FilmSizeOut
         * @description 成片尺寸的**推导声明值**（#367 / spec #363 US9）。
         *
         *     它**不是**实测值（CONTEXT「视频输出」：跑出来那条视频的真实宽高以节点为准），
         *     也不是用户直接填的尺寸——两条路线各有一份既有推导函数，这里只是把它们的结果
         *     投影给概览页：
         *
         *     - ``film_aspect``（导演台）：``director.film_canvas.film_size_for`` 的成片画幅，
         *       即向导唯一问一次的答案；旧会话没有这一问时（``film_size`` 整个为 ``None``，
         *       不是这里）本行不出。
         *     - ``video_output``（base／ref）：注入卡那份「声明优先、画布推导」定案
         *       （``injection_card.resolve_video_output``）；``canvas`` 是推导源画布，显式声明
         *       三元组时为空，``notes`` 是推导过程的说破行（比例档回退、面积夹档）。
         *
         *     ``source`` 让前端按路线换口径文案，而不是在前端再判一次路线；值本身**只由**
         *     这两份函数算出来（票面 AC：用例直接调该函数比对，前端不另算一遍）。
         */
        FilmSizeOut: {
            /** Canvas */
            canvas?: number[] | null;
            /** Height */
            height: number;
            /** Notes */
            notes?: string[];
            /**
             * Source
             * @enum {string}
             */
            source: "film_aspect" | "video_output";
            /** Width */
            width: number;
        };
        /**
         * FrameSelection
         * @description 帧槽选择（D4 spec §9）：首/尾各绑本会话一个 D3 素材，都可留空。
         *
         *     两个字段都是 ``asset_id``（``<会话标识>/<16 位内容哈希>``），不是路径；服务端
         *     负责归属与存在性校验。首尾都空＝显式跳过（降级为纯文字），不是「没带载荷」。
         */
        FrameSelection: {
            /** First */
            first?: string | null;
            /** Last */
            last?: string | null;
        };
        /**
         * HealthResponse
         * @description 健康状态资源。字段约定见 D1 spec §7.1；``data_root``–``missing_keys`` 见 #238，
         *     ``base_url`` 见 #237。
         */
        HealthResponse: {
            /** Base Url */
            base_url: string;
            /** Config Path */
            config_path: string;
            /** Data Root */
            data_root: string;
            /** Env Path */
            env_path: string;
            /** Missing Keys */
            missing_keys: string[];
            /** Service */
            service: string;
            /**
             * Status
             * @constant
             */
            status: "ok";
            /** Version */
            version: string;
        };
        /**
         * ImageSwapIn
         * @description 换图载荷（#431 fl2v 三档／#429 i2v 两档）：``slot`` 选哪一档，``asset_id``
         *     是新图（本会话已上传图片素材）。
         *
         *     ``segment`` 只在 ``slot="segment_tail"``／``slot="segment_first"`` 时必填
         *     （换哪一段的尾帧图／首帧图）；开场／全片终帧两档的段号由段表现推（开场恒
         *     第 1 段、终帧恒末段），带了就只能与那个段号一致——另写一份段号口径会让
         *     「换终帧却点名中间段」这种错配带着明确段号蒙混过关。``sha256`` 不由客户端
         *     带，服务端按盘上文件算（与同内容判据同一口径）。
         */
        ImageSwapIn: {
            /** Asset Id */
            asset_id: string;
            /**
             * Confirm Aspect Mismatch
             * @default false
             */
            confirm_aspect_mismatch: boolean;
            /** Segment */
            segment?: number | null;
            /** Slot */
            slot: string;
        };
        /**
         * JobStartIn
         * @description 起任务请求体（#417）：可选的「从此节点重试」落点。
         *
         *     不带 body、带空 body 与带 ``retry_from`` 三种形态并存：前两种与既有
         *     ``advance`` 逐字同形（旧客户端不带 body 照常工作），第三种才是本票新增。
         *     落点只给阶段 1 的链上节点名；链外由执行入口点名拒绝（409
         *     ``retry_node_not_in_chain``），不在这里先判一遍——两处判据会在并发下各说
         *     各话，这里只做归一。
         */
        JobStartIn: {
            /**
             * Retry From
             * @default
             */
            retry_from: string;
        };
        /** JobSummary */
        JobSummary: {
            /**
             * Cancel Requested
             * @default false
             */
            cancel_requested: boolean;
            /** Cancelled At Node */
            cancelled_at_node?: string | null;
            /**
             * Detail
             * @default
             */
            detail: string;
            /** Error Code */
            error_code?: string | null;
            /**
             * Finished At
             * @default
             */
            finished_at: string;
            /** Job Id */
            job_id: string;
            /**
             * Kind
             * @default advance
             */
            kind: string;
            /**
             * Started At
             * @default
             */
            started_at: string;
            /** Status */
            status: string;
        };
        /**
         * PipelineNodeOut
         * @description 一个进度节点（``node_manifest.NodeSpec`` 的投影）。
         *
         *     ``per_segment`` 为真时 ``label`` 是带 ``{n}`` 占位的模板（进度事件里的节点名带
         *     两位段号，如 ``segment_write-02``）；前端按段号展开，不在两边各写一份正则。
         */
        PipelineNodeOut: {
            /** Chain */
            chain: string;
            /** Children */
            children: string[];
            /** Code */
            code: string;
            /** Director Modes */
            director_modes: string[];
            /** Label */
            label: string;
            /** Modes */
            modes: string[];
            /** Per Segment */
            per_segment: boolean;
            /** Skip When */
            skip_when: string;
        };
        /**
         * PipelineNodesOut
         * @description 节点清单：链定义导出的全部节点（顺序即进度条的展示顺序）。
         */
        PipelineNodesOut: {
            /** Nodes */
            nodes: components["schemas"]["PipelineNodeOut"][];
        };
        /**
         * ProblemDetail
         * @description 统一错误资源（RFC 9457）。
         */
        ProblemDetail: {
            /** Code */
            code?: string | null;
            /** Detail */
            detail: string;
            /** Errors */
            errors?: components["schemas"]["ProblemFieldError"][] | null;
            /** Instance */
            instance: string;
            /** Status */
            status: number;
            /** Title */
            title: string;
            /**
             * Type
             * @default about:blank
             */
            type: string;
        };
        /**
         * ProblemFieldError
         * @description 422 校验错误元素：``{loc, msg, type}``。
         */
        ProblemFieldError: {
            /** Loc */
            loc: (string | number)[];
            /** Msg */
            msg: string;
            /** Type */
            type: string;
        };
        /**
         * ProgressNodeOut
         * @description 一个进度节点的持久状态（#416）：代码名 + 六态之一。
         *
         *     代码名与 ``GET /api/v1/pipeline-nodes`` 的 ``code`` 同源；带段号的步骤带 ``-NN``
         *     后缀（清单条目的 ``per_segment`` 为真）。前端按清单渲染，不在这一层翻译。
         */
        ProgressNodeOut: {
            /** Code */
            code: string;
            /** State */
            state: string;
        };
        /**
         * ProofreadConclusionOut
         * @description 校对结论的结构化形态（#288）：偏差与补漏两张清单。
         *
         *     人读的报告仍是待办的 ``reason``；这里供「改词再掷」消费。读图模型名是待办上的
         *     并列字段 ``vision_model``（#292），不塞进这张清单——它是「谁给的结论」，不是
         *     结论本身。缺省空清单而不是 ``None``：一张没有偏差的结论是合法值。
         */
        ProofreadConclusionOut: {
            /** Deviations */
            deviations?: components["schemas"]["ProofreadDeviationOut"][];
            /** Omissions */
            omissions?: components["schemas"]["ProofreadOmissionOut"][];
        };
        /**
         * ProofreadDeviationOut
         * @description 一条结构化偏差（#288）：描述原文 ``prompt_quote`` 与图中实见 ``observed``。
         *
         *     与 ``asset_proofread.Deviation`` 同形是**契约与领域件的两侧**，不是别名：领域件可以
         *     随判据演化，对外契约只承诺这三项。改词作业按它驱动，不从 ``reason`` 渲染文本反解析。
         */
        ProofreadDeviationOut: {
            /**
             * Aspect
             * @default
             */
            aspect: string;
            /**
             * Observed
             * @default
             */
            observed: string;
            /**
             * Prompt Quote
             * @default
             */
            prompt_quote: string;
        };
        /**
         * ProofreadOmissionOut
         * @description 一条结构化补漏（#288）：图里有 ``fact`` 而描述没有 ``aspect`` 那一项。
         */
        ProofreadOmissionOut: {
            /**
             * Aspect
             * @default
             */
            aspect: string;
            /**
             * Fact
             * @default
             */
            fact: string;
        };
        /**
         * RatioPresetOut
         * @description 比例档（``generation.RatioPreset`` 的投影）。
         *
         *     ``w_ratio / h_ratio`` 是比例的宽/高**份数**不是像素——与 ``RatioPreset`` 同名同义，
         *     前端据此显示「16:9」并知道约分后的份数。
         */
        RatioPresetOut: {
            /** H Ratio */
            h_ratio: number;
            /** Name */
            name: string;
            /** Sizes */
            sizes: components["schemas"]["CanvasSizeOut"][];
            /** W Ratio */
            w_ratio: number;
        };
        /**
         * RefCapacityOut
         * @description 参考素材官方容量四档（``ref_capacity`` 常量的投影）。
         *
         *     ``files`` 是**独立**上限不是三型之和（9+3+3=15 > 12）：前端按这四个数各自
         *     判红，不相加、不推算（#423 前前端曾镜像这份数，现只读契约）。
         */
        RefCapacityOut: {
            /** Audio */
            audio: number;
            /** Files */
            files: number;
            /** Picture */
            picture: number;
            /** Video */
            video: number;
        };
        /**
         * RefOut
         * @description 素材台账摘要（D7 spec §12）：语义名 / 官方三型 / 同类编号 / 素材标识。
         *
         *     这里回显的是**台账**（会话状态），不是上传目录的现扫结果；两者语义不同
         *     （``SessionDetail.assets`` 仍是目录现扫）。``asset_id`` 用来把摘要接到缩略图与
         *     媒体读取上。**没有本地路径字段**：工作台的素材只能走上传接口（spec §4.1）。
         */
        RefOut: {
            /** Asset Id */
            asset_id: string;
            /** Image Model */
            image_model?: string | null;
            /** Image Model Label */
            image_model_label?: string | null;
            /** Kind */
            kind: string;
            /** Name */
            name: string;
            /** Number */
            number: number;
            /**
             * Source
             * @default
             */
            source: string;
            /**
             * Status
             * @default
             */
            status: string;
        };
        /** RevisionIn */
        RevisionIn: {
            /** Layer */
            layer: string;
            /** Text */
            text: string;
        };
        /**
         * RevisionOut
         * @description 一条用户修订的对外回显：内部四档层次 + 意见原文（D4 spec §7）。
         *
         *     历史从**待办列表**重建（决议事件带着当时的载荷），与 ``stage_state.user_revisions``
         *     是两本账：前者是「用户在这张闸门上说过什么」，后者带轮次与落地标记、只给重跑用。
         */
        RevisionOut: {
            /** Layer */
            layer: string;
            /** Text */
            text: string;
        };
        /**
         * RollbackItem
         * @description 排除字段回滚点名：字段 ``section.key`` 与动作（restored/inserted/removed）。
         *
         *     ``restored`` = 原行被改值后改回原值；``inserted`` = 行/节被删后按原值补回；
         *     ``removed`` = 原文件无此字段而提交新增时移除。逐项点名的口径在 #390 AC。
         */
        RollbackItem: {
            /**
             * Action
             * @enum {string}
             */
            action: "restored" | "inserted" | "removed";
            /** Field */
            field: string;
        };
        /**
         * RouteCapabilitiesOut
         * @description 九行路线能力表（``routes`` 顺序即 ``all_route_capabilities()`` 的声明顺序）。
         */
        RouteCapabilitiesOut: {
            /** Routes */
            routes: components["schemas"]["RouteCapabilityOut"][];
        };
        /**
         * RouteCapabilityOut
         * @description 一条路线的能力描述符（``route_capabilities.RouteCapability`` 的 JSON 投影）。
         *
         *     字段名与描述符逐字同形，覆盖身份／流与阶段／产物与帧三组共 17 字段；
         *     ``root_frame_redo_frames`` 在描述符里是只读元组，JSON 投影为字符串数组。
         *     只做形状投影、不做任何默认值或推导——值全部现取自 ``RouteCapability`` 实例，
         *     确保端点不是第二张表。
         */
        RouteCapabilityOut: {
            /** Director Mode */
            director_mode: string;
            /** Emits Asset Prompts */
            emits_asset_prompts: boolean;
            /** Emits Frame Prompts */
            emits_frame_prompts: boolean;
            /** Emits Per Shot First Frames */
            emits_per_shot_first_frames: boolean;
            /** Frame Variant */
            frame_variant: string;
            /** Min Refs */
            min_refs: number;
            /** Mode */
            mode: string;
            /** Post Stage1 Flow */
            post_stage1_flow: string;
            /** Requires Opening Still */
            requires_opening_still: boolean;
            /** Root Frame Redo Frames */
            root_frame_redo_frames: string[];
            /** Segment Prompt Family */
            segment_prompt_family: string;
            /** Selectable */
            selectable: boolean;
            /** Shot Prompt Frame Variant */
            shot_prompt_frame_variant: string;
            /** Stage1 Mainstream Surface */
            stage1_mainstream_surface: boolean;
            /** Uses Asset Ledger */
            uses_asset_ledger: boolean;
            /** Uses Refs */
            uses_refs: boolean;
            /** Variant */
            variant: string;
        };
        /**
         * SegmentAssetOut
         * @description 本段实际要喂进 ComfyUI 的那几张参考图（D7 §10 / #258）。
         *
         *     ``number`` 是**段内重编号**后的 Picture 号（从 1 连续，段词正文里引用的就是它），
         *     ``original_number`` 是整片台账原号（溯源用）。界面**只读**：段内子集由系统算，
         *     没有任何手改入口——逐段手填等于把闭包算法搬到前端。
         */
        SegmentAssetOut: {
            /** Name */
            name: string;
            /** Number */
            number: number;
            /**
             * Original Number
             * @default 0
             */
            original_number: number;
        };
        /**
         * SegmentOut
         * @description 长片的一个执行段（D6 spec §11）：规划完成后进会话快照，详情一次取到。
         *
         *     ``index`` 是**1 起**的执行段号（与 ``segments/shot-NN.md`` 同号）；段状态在
         *     快照里，不靠 job 历史表达（``JOB_HISTORY_LIMIT`` 对 15 段偏紧）。
         */
        SegmentOut: {
            /** Assets */
            assets?: components["schemas"]["SegmentAssetOut"][];
            /**
             * Cache Notice
             * @default
             */
            cache_notice: string;
            /** Declared Frames */
            declared_frames?: number | null;
            /** End Frame */
            end_frame?: number | null;
            /**
             * End Hook
             * @default
             */
            end_hook: string;
            /** End S */
            end_s: number;
            /** Export Frames */
            export_frames?: number | null;
            /** Give Images */
            give_images?: string[];
            /** Guided */
            guided?: boolean | null;
            /** Index */
            index: number;
            /**
             * Prompt Artifact Id
             * @default
             */
            prompt_artifact_id: string;
            /** Segment Type */
            segment_type?: string | null;
            /**
             * Semantic Warning
             * @default
             */
            semantic_warning: string;
            /** Shots In Segment */
            shots_in_segment?: number[];
            /** Start Frame */
            start_frame?: number | null;
            /** Start S */
            start_s: number;
            /**
             * Status
             * @default pending
             */
            status: string;
            /**
             * Summary
             * @default
             */
            summary: string;
            /**
             * Video Asset Id
             * @default
             */
            video_asset_id: string;
        };
        /**
         * SegmentReopenIn
         * @description 换一段载荷（#397 导演台／#425 ref）：``feedback`` 是用户对本段成片的原话意见。
         *
         *     空/缺省＝换一段：ref 清本段 ``video_asset_id``、重挂 ``segment_video`` 待办，
         *     段词与段内参考素材子集不动（#265）；导演台级联作废第 N..末段（i2v 只本段 #384）
         *     并删缓存。非空＝带意见改词（后台任务：#397 导演台按「改词→重打包→记账→作废→
         *     删缓存」走；#425 ref 起 ``ref_rewrite`` 任务，只换段词 ``detailed_description``，
         *     其余保留面经 ``assert_ref_rewrite_preserved`` 强制断言，成功后才只废本段视频并
         *     挂新 ``segment_video`` 待办、不级联）。base 会话两档都不开，回 409
         *     ``segment_resubmit_unsupported``（中间段换掉会断开下一段帧锚，ADR 0023）。
         */
        SegmentReopenIn: {
            /**
             * Feedback
             * @default
             */
            feedback: string;
        };
        /**
         * SessionCreate
         * @description 建会话的 brief 一次性给全（spec §7；D7 §4.1 放开 ``ref``，D8 放开 ``director``）。
         *
         *     ``mode`` 只作普通字符串：三路线的合法性由 ``_validate_route_parameters`` 判，
         *     这样未知路线能拿到稳定的 ``director_mode_invalid``，而不是 pydantic 那份没有
         *     ``code`` 的通用 422。``ref`` 的参考素材与 ``director`` 的开场首帧**都不进创建
         *     表单**：前者是会话内资产（建好后上传），后者要等阶段 1 才有画幅可比。
         *
         *     导演台三个打包参数（节点 id / 段缓存名 / 段间引导模式）在创建时问齐，与 CLI
         *     「会话开头问一次」是同一时点（``wizard_director.ask_pack_settings``）。``director_mode``
         *     与 ``director_continuity_mode`` 用 ``None`` 表示「没给」：空串与省略在这两个字段
         *     上必须分开——引导模式省略要落默认 ``guide``，而不是落一个空串。
         */
        SessionCreate: {
            canvas?: components["schemas"]["CanvasIn"] | null;
            /** Canvases */
            canvases?: {
                [key: string]: [
                    number,
                    number
                ];
            };
            /** Clarification Pairs */
            clarification_pairs?: components["schemas"]["ClarificationPair"][];
            /**
             * Clarifications
             * @default
             */
            clarifications: string;
            /** Director Cache Name */
            director_cache_name?: string | null;
            /** Director Continuity Mode */
            director_continuity_mode?: string | null;
            /** Director Mode */
            director_mode?: string | null;
            /** Director Node Id */
            director_node_id?: string | null;
            /**
             * Draft
             * @default
             */
            draft: string;
            /**
             * Duration
             * @default 4
             */
            duration: number;
            /**
             * Language
             * @default Chinese
             */
            language: string;
            /**
             * Mode
             * @default base
             */
            mode: string;
            /** Plot */
            plot: string;
            /**
             * Style
             * @default Cinematic
             */
            style: string;
            /**
             * Variant
             * @default T2VA
             */
            variant: string;
            video_output?: components["schemas"]["VideoOutputIn"] | null;
        };
        /** SessionDetail */
        SessionDetail: {
            /** Action Items */
            action_items?: components["schemas"]["ActionItemOut"][];
            /** Artifacts */
            artifacts?: components["schemas"]["ArtifactInfo"][];
            /** Assets */
            assets?: components["schemas"]["Asset"][];
            brief: components["schemas"]["BriefOut"];
            /** Created At */
            created_at: string;
            current_job?: components["schemas"]["JobSummary"] | null;
            /** Director Notes */
            director_notes?: string[];
            film_size?: components["schemas"]["FilmSizeOut"] | null;
            /** Jobs */
            jobs?: components["schemas"]["JobSummary"][];
            /** Last Event Seq */
            last_event_seq: number;
            /** Legacy */
            legacy: boolean;
            /** Mode */
            mode: string;
            /** Plot */
            plot: string;
            progress?: components["schemas"]["SessionProgressOut"];
            /** Revision */
            revision: number;
            /** Segments */
            segments?: components["schemas"]["SegmentOut"][];
            /** Session Id */
            session_id: string;
            /**
             * Status
             * @enum {string}
             */
            status: "created" | "running" | "awaiting_human" | "completed" | "failed" | "cancelled" | "interrupted";
            /** Updated At */
            updated_at: string;
            /** Variant */
            variant: string;
        };
        /** SessionPage */
        SessionPage: {
            /** Items */
            items: components["schemas"]["SessionSummary"][];
            /** Next Cursor */
            next_cursor?: string | null;
        };
        /**
         * SessionProgressOut
         * @description 当前/最近一次跑的进度快照（#416）：应跑总数 + 逐节点完成态。
         *
         *     空表＋总数 0 是合法的「还没开跑」（旧会话也读成这样）。前端拿它恢复完成态，
         *     不靠事件流补发「最近一条进度」猜——补发只有一条，跑过的节点会全丢。
         */
        SessionProgressOut: {
            /** Nodes */
            nodes?: components["schemas"]["ProgressNodeOut"][];
            /**
             * Total
             * @default 0
             */
            total: number;
        };
        /** SessionSummary */
        SessionSummary: {
            /** Created At */
            created_at: string;
            /** Legacy */
            legacy: boolean;
            /** Mode */
            mode: string;
            /** Plot */
            plot: string;
            /** Revision */
            revision: number;
            /** Session Id */
            session_id: string;
            /**
             * Status
             * @enum {string}
             */
            status: "created" | "running" | "awaiting_human" | "completed" | "failed" | "cancelled" | "interrupted";
            /** Updated At */
            updated_at: string;
            /** Variant */
            variant: string;
        };
        /**
         * SettingsFile
         * @description 一份设置文件的读回形态：名字、绝对路径、存在状态、全文、SHA-256 版本。
         */
        SettingsFile: {
            /** Content */
            content: string;
            /** Exists */
            exists: boolean;
            /** Name */
            name: string;
            /** Path */
            path: string;
            /** Version */
            version: string;
        };
        /**
         * SettingsList
         * @description ``GET /api/v1/settings`` 响应：固定顺序四份。
         */
        SettingsList: {
            /** Files */
            files: components["schemas"]["SettingsFile"][];
        };
        /**
         * SettingsPutRequest
         * @description ``PUT`` 请求：正文与读回时的版本（缺失文件新建时版本为 ``""``）。
         */
        SettingsPutRequest: {
            /** Content */
            content: string;
            /**
             * Version
             * @default
             */
            version: string;
        };
        /**
         * SettingsPutResponse
         * @description ``PUT`` 成功响应：最终落盘路径、新版本、最终内容与回滚清单。
         */
        SettingsPutResponse: {
            /** Content */
            content: string;
            /** Name */
            name: string;
            /** Path */
            path: string;
            /** Rollbacks */
            rollbacks?: components["schemas"]["RollbackItem"][];
            /** Version */
            version: string;
        };
        /** VideoOutputIn */
        VideoOutputIn: {
            /** Megapixels */
            megapixels: number;
            /** Multiple */
            multiple: number;
            /** Ratio */
            ratio: string;
        };
        /** VideoOutputOut */
        VideoOutputOut: {
            /** Megapixels */
            megapixels: number;
            /** Multiple */
            multiple: number;
            /** Ratio */
            ratio: string;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    get_artifact_content_api_v1_artifacts__artifact_id__content_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 文本产物全文（UTF-8，1 MiB 上限）或媒体产物的整份字节。 */
            200: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": string;
                    "image/png": string;
                    "text/plain": string;
                    "video/mp4": string;
                };
            };
            /** @description 媒体产物的单段字节范围（Range: bytes=…）。 */
            206: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description bytes <start>-<end>/<len> */
                    "Content-Range"?: string;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": string;
                    "image/png": string;
                    "video/mp4": string;
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 产物不存在、标识越界，或该名字不在登记范围内（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 文本产物超过 1 MiB（problem+json） */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 媒体产物的 Range 越界、语法非法或多段（problem+json）；带 Content-Range: bytes *\/<len> */
            416: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    head_artifact_content_api_v1_artifacts__artifact_id__content_head: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 与 GET 同头、无体。 */
            200: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 媒体产物的字节范围，与 GET 同头、无体。 */
            206: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description bytes <start>-<end>/<len> */
                    "Content-Range"?: string;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 产物不存在、标识越界，或该名字不在登记范围内（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 文本产物超过 1 MiB（problem+json） */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 媒体产物的 Range 越界、语法非法或多段（problem+json）；带 Content-Range: bytes *\/<len> */
            416: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_auth_token_api_v1_auth_token_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AuthTokenResponse"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_canvas_presets_api_v1_canvas_presets_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CanvasPresetsOut"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_clarification_questions_api_v1_clarification_questions_get: {
        parameters: {
            query: {
                /** @description 视频主题；问题按它现生成 */
                topic: string;
                /** @description 条数上限；省略时取 pipeline.max_clarification_rounds，<= 0 表示不问 */
                limit?: number | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": string[];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 澄清问题生成失败：网关/超时/空输出（problem+json） */
            502: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_diagnostics_bundle_api_v1_diagnostics_bundle_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 诊断包 zip：清单、环境信息、脱敏配置快照、日志窗口、各会话状态与事件流、文本产物副本（不含密钥与素材媒体）。 */
            200: {
                headers: {
                    /** @description 恒为 no-store（诊断包含本机路径，不许被缓存） */
                    "Cache-Control"?: string;
                    /** @description attachment；文件名按 RFC 5987 编码（filename*=UTF-8''…） */
                    "Content-Disposition"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": string;
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_health_api_v1_health_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HealthResponse"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_media_api_v1_media__asset_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 整份字节；Content-Type 由素材的实际格式决定。 */
            200: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": string;
                    "audio/mpeg": string;
                    "audio/wav": string;
                    "image/jpeg": string;
                    "image/png": string;
                    "image/webp": string;
                    "video/mp4": string;
                    "video/webm": string;
                };
            };
            /** @description 单段字节范围（Range: bytes=…）。 */
            206: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description bytes <start>-<end>/<len> */
                    "Content-Range"?: string;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/zip": string;
                    "audio/mpeg": string;
                    "audio/wav": string;
                    "image/jpeg": string;
                    "image/png": string;
                    "image/webp": string;
                    "video/mp4": string;
                    "video/webm": string;
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 素材不存在、标识越界，或不是素材命名形态（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Range 越界、语法非法或多段（problem+json）；带 Content-Range: bytes *\/<len> */
            416: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    head_media_api_v1_media__asset_id__head: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 与 GET 同头、无体。 */
            200: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 与 GET 同头、无体。 */
            206: {
                headers: {
                    /** @description 恒为 bytes（单段） */
                    "Accept-Ranges"?: string;
                    /** @description inline；显示名按 RFC 5987 编码 */
                    "Content-Disposition"?: string;
                    /** @description 本次响应的字节数（HEAD 时为 GET 会给的字节数） */
                    "Content-Length"?: number;
                    /** @description bytes <start>-<end>/<len> */
                    "Content-Range"?: string;
                    /** @description 缓存标识（素材即内容哈希） */
                    ETag?: string;
                    /** @description 文件修改时间（HTTP-date） */
                    "Last-Modified"?: string;
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 素材不存在、标识越界，或不是素材命名形态（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Range 越界、语法非法或多段（problem+json）；带 Content-Range: bytes *\/<len> */
            416: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_pipeline_nodes_api_v1_pipeline_nodes_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PipelineNodesOut"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_ref_capacity_api_v1_ref_capacity_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RefCapacityOut"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_route_capabilities_api_v1_route_capabilities_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RouteCapabilitiesOut"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_sessions_api_v1_sessions_get: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionPage"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    create_session_api_v1_sessions_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SessionCreate"];
            };
        };
        responses: {
            /** @description 幂等重放：返回第一次的结果 */
            200: {
                headers: {
                    /** @description 重放标记；首次创建不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionDetail"];
                };
            };
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_session_api_v1_sessions__session_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    delete_session_api_v1_sessions__session_id__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话不存在，或标识越界/不是会话目录（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话有任务在跑（session_busy，problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_action_items_api_v1_sessions__session_id__action_items_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ActionItemOut"][];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    resolve_action_item_api_v1_sessions__session_id__action_items__item_id__resolve_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
                item_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ActionItemResolve"];
            };
        };
        responses: {
            /** @description 决议已受理，需要重跑的决议在后台执行（异步），响应体为任务摘要；只挂待办的闸门不启动任务，此时响应体为 null。现行闸门是导演台段首帧词／段尾帧词审批的 approve；旧链帧链通过审查等闸门为 legacy 兼容（#445）。 */
            202: {
                headers: {
                    /** @description 重放标记；首次决议不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"] | null;
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 待办不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话/待办状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_artifacts_api_v1_sessions__session_id__artifacts_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ArtifactInfo"][];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    list_assets_api_v1_sessions__session_id__assets_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Asset"][];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    upload_asset_api_v1_sessions__session_id__assets_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "multipart/form-data": {
                    /** Format: binary */
                    file: string;
                    /** @description 参考素材的语义名；带上即登记进台账（会话内唯一，起跑后不允许再登记），不带则按普通素材上传。 */
                    name?: string;
                };
            };
        };
        responses: {
            /** @description 幂等重放：返回第一次写入的素材 */
            200: {
                headers: {
                    /** @description 重放标记；首次上传不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Asset"];
                };
            };
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Asset"];
                };
            };
            /** @description 请求不是可解析的 multipart 表单，或缺 file 字段（problem+json） */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 历史会话只读、幂等键已用于另一份内容，或 ref 会话已起跑（asset_locked）（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 超过该类型上限，已中止写入（problem+json） */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 魔数不在白名单，或声明的扩展名与内容不符（problem+json） */
            415: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 磁盘写入失败（problem+json） */
            507: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    delete_asset_api_v1_sessions__session_id__assets__asset_id__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 素材不存在，或不属于 URL 里那个会话（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description base 会话调用（route_mismatch）、会话已起跑（asset_locked）或历史会话只读（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    reopen_asset_api_v1_sessions__session_id__assets__asset_id__reopen_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 已打回：返回按这一件重挂出的 asset_image 待办 */
            200: {
                headers: {
                    /** @description 重放标记；首次换图不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ActionItemOut"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话不存在，或这一件不在本会话的素材台账里（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 路线不是 ref、素材循环已结束、这一件已放弃/还没定稿，或会话有任务在跑（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    replace_director_asset_api_v1_sessions__session_id__assets__asset_id__replace_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
                asset_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["AssetReplaceIn"];
            };
        };
        responses: {
            /** @description 已受理替换：返回替换作业的摘要（后台补写废段＋强制重打） */
            200: {
                headers: {
                    /** @description 重放标记；首次替换不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"];
                };
            };
            /** @description 段缓存目录越界，未删除任何文件（problem+json） */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话不存在，或这一件不在本会话的素材台账里（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 路线不是导演台 r2v、素材循环未走完、这一件还没定稿，或会话有任务在跑（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 新正本不是图片、不属于本会话，或与现行正本同内容（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    replace_director_image_api_v1_sessions__session_id__director_image_swap_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ImageSwapIn"];
            };
        };
        responses: {
            /** @description 已受理换图：返回替换作业的摘要（后台删词＋强制重打） */
            200: {
                headers: {
                    /** @description 重放标记；首次换图不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"];
                };
            };
            /** @description 段缓存目录越界，未删除任何文件（problem+json） */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话不存在，或新图不在本会话的素材里（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 路线不是导演台 fl2v／i2v（或槽位与路线不配）、或会话有任务在跑（image_swap_unsupported / session_busy，problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 槽位不存在（该段没有对应帧槽）、新图非图片、或与现行图同内容（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    stream_events_api_v1_sessions__session_id__events_get: {
        parameters: {
            query?: {
                last_event_id?: string | null;
            };
            header?: {
                "Last-Event-ID"?: string | null;
            };
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description 事件流（SSE）。快照优先：先 GET 详情拿快照，再订阅本流；断线重连带 Last-Event-ID（或 ?last_event_id=）时先补发序号更大的事件，再补发一条 游标之前最近的 job.progress（刷新后仍能显示当前节点）；序号超出事件流尾号时响应头带 X-Resync-Required: true，要求客户端重取快照。每 15 秒一条心跳注释行；同一会话允许多条并发订阅。 */
            200: {
                headers: {
                    /** @description 缺口补不上，需要重新 GET 详情拿快照 */
                    "X-Resync-Required"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "text/event-stream": string;
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Last-Event-ID 不是事件序号（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    start_job_api_v1_sessions__session_id__jobs_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["JobStartIn"] | null;
            };
        };
        responses: {
            /** @description 任务已受理（异步执行） */
            202: {
                headers: {
                    /** @description 重放标记；首次起任务不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 任务不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话/任务状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_job_api_v1_sessions__session_id__jobs__job_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 任务不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话/任务状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    cancel_job_api_v1_sessions__session_id__jobs__job_id__cancel_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JobSummary"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 任务不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话/任务状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    reopen_segment_api_v1_sessions__session_id__segments__index__reopen_post: {
        parameters: {
            query?: never;
            header?: {
                "Idempotency-Key"?: string | null;
            };
            path: {
                session_id: string;
                index: number;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["SegmentReopenIn"] | null;
            };
        };
        responses: {
            /** @description 段已打回（或改词已受理）：ref 空 feedback 返回新挂出的 segment_video 待办；带 feedback（#397 导演台／#425 ref）返回改词 job 摘要；导演台空 feedback 级联后没有立刻可返回的待办，响应体为 null */
            200: {
                headers: {
                    /** @description 重放标记；首次换段不返回该头 */
                    "Idempotency-Replayed"?: string;
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ActionItemOut"] | components["schemas"]["JobSummary"] | null;
                };
            };
            /** @description 级联要删的路径越出配置根，一个文件都没删（problem+json） */
            400: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话或段不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 会话/段状态冲突（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    get_settings_api_v1_settings_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SettingsList"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 资源不存在（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 请求参数校验失败（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
    put_settings_api_v1_settings__name__put: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                name: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["SettingsPutRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SettingsPutResponse"];
                };
            };
            /** @description 缺少或无效的工作台访问令牌（problem+json） */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description Host/Origin 不是本机回环地址（problem+json） */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 白名单外文件名（problem+json） */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 版本冲突：现盘哈希与请求版本不一致（problem+json） */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 正文超过 64 KiB（problem+json） */
            413: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 内容校验不过（problem+json） */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 服务器内部错误（problem+json） */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
            /** @description 备份写失败，已中止保存（problem+json） */
            507: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetail"];
                };
            };
        };
    };
}
