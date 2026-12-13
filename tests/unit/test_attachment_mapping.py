from tests.support.schemas import account_case, CHAT, TABLE
from tests.support.encrypted import Engine
from tests.support.live import conversation_messages
import pytest


@pytest.mark.parametrize('extra_type', [None, 1, 2])
def test_exact_file_mapping_uses_only_supported_hardlinks(tmp_path, extra_type):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.attachments.resolver import resolve_attachment
    import hashlib
    title=b'original.txt';local=b'local-copy.txt'
    nested=b'\x0a'+bytes([len(title)])+title+b'\x12'+bytes([len(local)])+local
    packed=b'\x0a'+bytes([len(nested)])+nested
    xml='<msg><appmsg><title>original.txt</title><type>6</type><appattach><totallen>4</totallen><md5>'+hashlib.md5(b'test').hexdigest()+'</md5></appattach></appmsg></msg>'
    cfg=account_case(tmp_path,changes={
      'message/message_0.db':f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,{(6<<32)|49},1,1700000000,'{xml}',0)",
      'message/message_resource.db':f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}'); INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES(5,1,1,123,{(6<<32)|49},1700000000); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,data_index,packed_info) VALUES(7,5,3342339,4,1,'index',x'{packed.hex()}')",
      'hardlink/hardlink.db':f"INSERT INTO dir2id(rowid,username) VALUES(1,'2026-01'); INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES('{hashlib.md5(b'test').hexdigest()}',1,'local-copy.txt',4,1,0)"})
    path=cfg.account_root/'msg/file/2026-01/local-copy.txt';path.parent.mkdir();path.write_bytes(b'test')
    other=cfg.account_root/'msg/file/2026-02/local-copy.txt';other.parent.mkdir();other.write_bytes(b'wrong')
    if extra_type is not None:
        with Engine(cfg.account_root/'db_storage/hardlink/hardlink.db') as writer:
            writer.run(f"INSERT INTO dir2id(rowid,username) VALUES(2,'2026-02'); INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES('{hashlib.md5(b'test').hexdigest()}',{extra_type},'local-copy.txt',4,2,0)")
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs=a.attachment_refs(message)
    assert len(refs)==1
    with resolve_attachment(refs[0],cfg) as result:
        if extra_type == 1:
            assert result.availability=='identity_mismatch'
            assert result.handle is None
        else:
            assert refs[0].original_filename=='original.txt'
            assert result.availability=='original_available'
            assert result.handle.read()==b'test'


def test_conflicting_resource_mapping_cannot_return_original(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.attachments.models import AttachmentRef
    from wechat_bridge.attachments.resolver import resolve_attachment
    cfg=account_case(tmp_path)
    ref=AttachmentRef('attachment_conflict','message_test','file','msg/file/x',mapping_provenance='conflicting')
    with resolve_attachment(ref,cfg) as result:
        assert result.availability=='identity_mismatch'


def test_duplicate_resource_records_report_conflict_in_adapter(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg=account_case(tmp_path,changes={
      'message/message_0.db':f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,{(6<<32)|49},1,1700000000,'<msg><appmsg><type>6</type><title>File</title></appmsg></msg>',0)",
      'message/message_resource.db':f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}'); INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES(5,1,1,123,{(6<<32)|49},1700000000),(6,1,1,123,{(6<<32)|49},1700000000); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status) VALUES(1,5,3342339,4,1),(2,6,3342339,4,1)"})
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs=a.attachment_refs(message)
    assert len(refs)==1
    assert refs[0].mapping_provenance=='conflicting'
    # A fresh process resolves the derived conflict ID through its attachment index, never by name.
    from wechat_bridge.search.repository import QueryRepository
    fresh=QueryRepository(cfg,adapter_factory=lambda c: open_adapter(c,build='270102'))
    assert fresh.attachment_ref(refs[0].attachment_id).mapping_provenance=='conflicting'
    assert [i['attachment_id'] for i in fresh.list_attachments()['items']]==[refs[0].attachment_id]


def test_a_resource_without_detail_rows_resolves_by_its_derived_id(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.search.repository import QueryRepository
    cfg=account_case(tmp_path,changes={
      'message/message_0.db':f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,{(6<<32)|49},1,1700000000,'<msg><appmsg><type>6</type><title>File</title></appmsg></msg>',0)",
      'message/message_resource.db':f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}'); INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES(5,1,1,123,{(6<<32)|49},1700000000)"})
    repo=QueryRepository(cfg,adapter_factory=lambda c: open_adapter(c,build='270102'))
    listed=repo.list_attachments()['items']
    assert len(listed)==1
    fresh=QueryRepository(cfg,adapter_factory=lambda c: open_adapter(c,build='270102'))
    assert fresh.attachment_ref(listed[0]['attachment_id']).attachment_id==listed[0]['attachment_id']


def _file_case(tmp_path, resource_type, title=b'report.docx'):
    import hashlib
    nested=b'\x0a'+bytes([len(title)])+title+b'\x12'+bytes([len(title)])+title
    packed=b'\x0a'+bytes([len(nested)])+nested
    digest=hashlib.md5(b'test').hexdigest()
    cfg=account_case(tmp_path,changes={
      'message/message_0.db':f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,{(6<<32)|49},1,1700000000,'<msg><appmsg><type>6</type><title>{title.decode()}</title></appmsg></msg>',0)",
      'message/message_resource.db':f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}'); INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES(5,1,1,123,{(6<<32)|49},1700000000); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info) VALUES(7,5,{resource_type},4,1,x'{packed.hex()}')",
      'hardlink/hardlink.db':f"INSERT INTO dir2id(rowid,username) VALUES(1,'2026-01'); INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES('{digest}',1,'{title.decode()}',4,1,0)"})
    path=cfg.account_root/'msg/file/2026-01'/title.decode();path.parent.mkdir();path.write_bytes(b'test')
    return cfg


# Observed on 4.2.1 build 270604: the high bits name the extension class
# (pdf, docx, xlsx, zip/rar, none); the low 16 bits are 3 for every file.
@pytest.mark.parametrize('resource_type', [3342339, 3407875, 2031619, 720899, 65539, 3])
def test_every_file_extension_class_maps_to_its_hardlink(tmp_path, resource_type):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.attachments.resolver import resolve_attachment
    cfg=_file_case(tmp_path,resource_type)
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs=a.attachment_refs(message)
    assert len(refs)==1 and refs[0].mapping_provenance=='resource_hardlink'
    with resolve_attachment(refs[0],cfg) as result:
        assert result.availability=='original_available'
        assert result.handle.read()==b'test'


@pytest.mark.parametrize('resource_type', [65537, 131073, 3342340])
def test_a_file_row_without_the_file_marker_stays_unsupported(tmp_path, resource_type):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg=_file_case(tmp_path,resource_type)
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs=a.attachment_refs(message)
    assert len(refs)==1
    assert refs[0].mapping_provenance=='unsupported'
    assert refs[0].diagnostic_code=='attachment_metadata_variant_unsupported'


def test_image_rows_map_to_original_hd_and_thumbnail_files(tmp_path):
    import hashlib
    from datetime import UTC, datetime
    from tests.support.images import png
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.attachments.resolver import resolve_attachment
    from wechat_bridge.search.repository import QueryRepository
    from PIL import Image
    import io
    def image(width):
        out=io.BytesIO();Image.new('RGB',(width,2),(10,20,30)).save(out,'PNG');return out.getvalue()
    files={'.dat':image(4),'_h.dat':image(8),'_t.dat':image(2)}
    resource='ab'*16;info=b'\x12\x22\x0a\x20'+resource.encode()
    cfg=account_case(tmp_path,changes={
      'message/message_0.db':f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(1,123,3,1,1700000000,'<msg><img /></msg>',0)",
      'message/message_resource.db':f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}'); INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time,packed_info) VALUES(5,1,1,123,3,1700000000,x'{info.hex()}'); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status) VALUES(1,5,131073,{len(files['.dat'])},1),(2,5,65537,{len(files['_h.dat'])},1),(3,5,262145,{len(files['_t.dat'])},1)"})
    month=datetime.fromtimestamp(1700000000,UTC).astimezone().strftime('%Y-%m')
    folder=cfg.account_root/f'msg/attach/{hashlib.md5(CHAT.encode()).hexdigest()}/{month}/Img';folder.mkdir(parents=True)
    for suffix,data in files.items():
        (folder/(resource+suffix)).write_bytes(data)
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs={r.representation:r for r in a.attachment_refs(message)}
    assert set(refs)=={'original','hd','thumbnail'}
    assert refs['hd'].relative_path.endswith(resource+'_h.dat')
    expected={'original':('original_available',4),'hd':('original_available',8),'thumbnail':('thumbnail_only',2)}
    for name,ref in refs.items():
        with resolve_attachment(ref,cfg) as result:
            assert result.representation==name
            assert (result.availability,result.decoded.width)==expected[name]
    repo=QueryRepository(cfg,adapter_factory=lambda c: open_adapter(c,build='270102'))
    listed=repo.list_attachments(representation='hd')['items']
    assert [i['attachment_id'] for i in listed]==[refs['hd'].attachment_id]
    assert listed[0]['availability']=='local_unverified'


@pytest.mark.parametrize('title', [b'sample_t.dat', b'sample_h.dat'])
def test_a_file_named_like_an_image_copy_keeps_its_original_label(tmp_path, title):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.attachments.resolver import resolve_attachment
    cfg=_file_case(tmp_path,3342339,title)
    a=open_adapter(cfg,build='270102');chat=next(c for c in a.conversations() if c.source_username==CHAT);message=conversation_messages(a, chat.conversation_id)[0]
    refs=a.attachment_refs(message)
    with resolve_attachment(refs[0],cfg) as result:
        assert (result.representation,result.availability)==('original','original_available')
