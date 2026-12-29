"""Fixtures for a freshly initialized W2 instance. Never called against a supplied DSN."""
import hashlib
import json
import secrets
from datetime import datetime, UTC


def seed(db):
    from sparkrise.modules.account.application.password_service import hash_password
    now = datetime.now(UTC).replace(tzinfo=None)
    tenant = dict(tenant_id='tenantA')
    workspace = dict(**tenant, workspace_id='ws1')
    library = dict(**workspace, library_id='libA')
    scope = dict(**library, business_node_id='node1')
    digest = hashlib.sha256(b'w2').digest()
    def add(table, **values):
        values.setdefault('created_at', now)
        if table != 'asset_business_node_closure':
            values.setdefault('updated_at', now)
        args = [json.dumps(v) if isinstance(v, (list,dict)) else v for v in values.values()]
        # Table and column names are constants in this file, never read from the browser.
        columns = ','.join(f'`{k}`' for k in values)
        db.execute(f"INSERT INTO `{table}` ({columns}) VALUES ({','.join(['%s']*len(args))})",args)

    add('account_tenant', **tenant, name='W2 tenant', status='active',settings_version=1)
    add('account_account',account_id='w2editor',account_name='w2editor',display_name='W2 编辑',
        password_hash=hash_password('W2!a'+secrets.token_hex(14)),status='enabled')
    add('account_membership', **tenant, membership_id='membership1',account_id='w2editor',
        role_code='admin',status='active',permission_version=1)
    for i,cap in enumerate('brand_profile asset_manage plan_manage content_edit publish data_view_export account_manage conversation_use'.split()):
        add('account_role_capability',**tenant,role_capability_id=f'rc{i}',role='admin',capability=cap,allowed=1)
    add('account_membership_scope',**tenant,membership_id='membership1',grant_id='grant1',
        resource_type='library',resource_id='libA',actions=['read'],include_descendants=1)
    add('account_workspace',**workspace,name='W2 workspace',status='active')
    for kind,key in [('tenant','tenantA'),('workspace','ws1')]:
        add('account_points_account',**tenant,workspace_id=key if kind=='workspace' else None,
            points_account_id='points'+kind,scope_kind=kind,scope_key=key,total_points=0,reserved_points=0)
    from tools.bootstrap.seed_points_policy import POLICY_BODY
    add('account_business_policy',policy_id='w2price',catalog_scope='global',scope_key='platform',
        policy_key='points_quote',active_key='points_quote',status='active',activated_at=now,version_no=1,
        schema_version='policy-document.v1',policy_body=POLICY_BODY)
    add('account_platform_operator',operator_id='w2admin',oidc_issuer='https://id.invalid',oidc_subject='w2',
        display_name='W2 观察',role_codes=['platform_admin'],status='active',permission_version=1)
    add('asset_library',**library,library_name='W2 library',status='enabled',active_name='w2 library')
    add('asset_business_node',**library,node_id='node1',node_type_code='library_root',attributes={},status='active')
    add('asset_business_node_closure',**library,ancestor_node_id='node1',descendant_node_id='node1',depth=0)
    for name in ['probeA','probeB','probeC']:
        add('asset_asset',**scope,asset_id=name,asset_type='image',file_key='w2/'+name+'.png',
            size_bytes=128,sha256=hashlib.sha256(name.encode()).digest(),tags=[],ai_tags=[],
            status='failed' if name=='probeC' else 'ready',uploader='w2editor',channels=[],angles_3d=[],
            project_tags=[],rights_status='cleared')
    add('plan_plan',**scope,plan_id='plan1',product_stage='launch',audience='W2',
        scenes=['室内'],selling_points=['W2'],content_style=['实拍'],platforms=['douyin'],
        plan_period='7',priority_products=[],custom_fields={},knowledge_ids=[],model_snapshot={},
        last_run_version=1,input_snapshot={},status='draft')
    add('plan_content_item',**scope,content_id='content1',plan_id='plan1',schedule_date=now.date(),
        title='W2 脚本',requires_reconfirmation=0)
    add('plan_script_revision',**scope,script_revision_id='revision1',content_id='content1',
        version_no=1,title='W2 脚本',script='W2 样例',storyboard=[],input_hash=digest,status='draft')
    add('conversation_conversation',**scope,conversation_id='conversation1',owner_account_id='w2editor',
        title='W2 对话',status='active',scope_snapshot=scope)
    add('insight_report',**scope,report_id='report1',report_type='content_performance',target_id='content1',
        conclusion='W2 观察',evidence=[],detail={},model_snapshot={},data_snapshot={},data_hash=digest,
        result_schema_version='1',evidence_status='valid',last_run_version=1)
    add('viral_viral',**scope,viral_id='viral1',import_type='text',source_text='W2 文本',structure_json={},
        hooks=[],degrades=[],status='ready',source_revision=1,source_hash=digest,rights_declaration={},last_run_version=1)
    add('viral_viral_version',**scope,viral_id='viral1',version_id='viralver1',version_no=1,
        adapted_script='W2 仿写',knowledge_ids=[],model_snapshot={},input_hash=digest,source_snapshot={},status='draft')
    add('production_workflow_run',**scope,run_id='run1',run_type='production.generate',aggregate_type='generate_task',
        aggregate_id='task1',aggregate_revision=1,command_id='command1',input_hash=digest,status='succeeded',
        next_attempt_at=now,deadline_at=now,max_attempts=1,max_steps=1,max_tokens=0,max_cost=0,
        budget_currency='CNY',scope_snapshot=scope,access_scope='workspace')
    add('production_generate_task',**scope,task_id='task1',content_id='content1',mode='pure',
        knowledge_ids=[],asset_refs=[],cost_points=0,idempotency_key='W2-task1',model_snapshot={},
        workflow_run_id='run1',last_run_version=1,script_snapshot={},input_hash=digest,source_snapshot={},
        status='ready',progress=100)
