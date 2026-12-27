#!/usr/bin/env python3
"""Apply only to disposable, pinned PHP 8.5.13 ZTS experiment sources."""
import pathlib, re, sys
root=pathlib.Path(sys.argv[1])
version_header=(root/"main/php_version.h").read_text()
version_parts=tuple(int(re.search(r"^#define PHP_"+name+r"_VERSION\s+(\d+)\s*$",version_header,re.M).group(1)) for name in ("MAJOR","MINOR"))
assert version_parts >= (8,1), "PHP before 8.1 is outside the supported runtime scope"
p=root/'TSRM/TSRM.c';s=p.read_text()
marker='/* fetches the requested resource for the current thread */'
assert s.count(marker)==1
code=r'''
/* Experimental standalone harness only. Not part of Tensekai's installed SDK.
 * Up to 32 additional TSRM resource sets, pinned to one OS thread. No PHP call may
 * be active on the C driver stack while selecting another set. No arbitrary
 * pointer input, no migration, no dynamic extension/TSRM registration.
 * The allocator, executor, and module resources are constructed normally,
 * not memcpy'd from an already live request. External library TLS and
 * process-global side effects are NOT virtualized by this experiment. */
static TSRM_TLS tsrm_tls_entry *probe_root;
enum { TENSEKAI_TSRM_CAPACITY = 32 };
static TSRM_TLS tsrm_tls_entry *probe_slots[TENSEKAI_TSRM_CAPACITY];
static TSRM_TLS int probe_resource_count;

TSRM_API int tensekai_tsrm_probe_create(int slot)
{
    if (slot < 0 || slot >= TENSEKAI_TSRM_CAPACITY || probe_slots[slot] ||
        !tsrm_tls_get()) return 0;
    if (!probe_root) {
        probe_root = tsrm_tls_get();
        probe_resource_count = id_count;
    }
    if (tsrm_tls_get() != probe_root || id_count != probe_resource_count)
        return 0;
    tsrm_mutex_lock(tsmm_mutex);
    allocate_new_resource(&probe_slots[slot], tsrm_thread_id());
    set_thread_local_storage_resource_to(probe_root);
    tsrm_mutex_unlock(tsmm_mutex);
    return 1;
}

TSRM_API int tensekai_tsrm_probe_select(int slot)
{
    tsrm_tls_entry *current = tsrm_tls_get();
    if (!probe_root || !current || id_count != probe_resource_count) return 0;
    int known = current == probe_root;
    for (int i = 0; i < TENSEKAI_TSRM_CAPACITY && !known; i++)
        known = current == probe_slots[i];
    if (!known) return 0;
    if (slot == -1) {
        set_thread_local_storage_resource_to(probe_root);
        return 1;
    }
    if (slot < 0 || slot >= TENSEKAI_TSRM_CAPACITY || !probe_slots[slot]) return 0;
    set_thread_local_storage_resource_to(probe_slots[slot]);
    return 1;
}

TSRM_API int tensekai_tsrm_probe_destroy(int slot)
{
    if (slot < 0 || slot >= TENSEKAI_TSRM_CAPACITY || !probe_slots[slot] ||
        tsrm_tls_get() != probe_root || id_count != probe_resource_count)
        return 0;
    tsrm_mutex_lock(tsmm_mutex);
    tsrm_tls_entry *entry = probe_slots[slot];
    set_thread_local_storage_resource_to(entry);
    ts_free_resources(entry);
    set_thread_local_storage_resource_to(probe_root);
    free(entry);
    probe_slots[slot] = NULL;
    tsrm_mutex_unlock(tsmm_mutex);
    int live = 0;
    for (int i = 0; i < TENSEKAI_TSRM_CAPACITY; i++) live += probe_slots[i] != NULL;
    if (!live) {
        probe_root = NULL;
        probe_resource_count = 0;
    }
    return 1;
}
'''
if version_parts >= (8,6):
    # Match upstream's allocation/free pair with the fixed TSRM front.
    code=code.replace('free(entry);','free((char *)entry - tsrm_reserved_front);')
    code=code.replace('    tsrm_mutex_lock(tsmm_mutex);\n    allocate_new_resource',r"""    tsrm_mutex_lock(tsmm_mutex);
    for (int i=0;i<id_count;i++) {
        if (!resource_types_table[i].done && resource_types_table[i].tls_addr) {
            tsrm_mutex_unlock(tsmm_mutex);
            return 0;
        }
    }
    allocate_new_resource""")
p.write_text(s.replace(marker,code+'\n'+marker))
print('TENSEKAI_TSRM_EXPERIMENT_PATCH_OK')


# PHP 8.5.13 URI/WHATWG has three raw OS-thread TLS structs whose
# RINIT allocates from the active Zend heap. A detached TSRM request
# must not overwrite another request's parser/arena/IDNA state.
# Register all three together during MINIT, before detached slots exist.
if version_parts < (8,5):
    # No URI extension exists before PHP 8.5; unexpected backports fail closed.
    assert not (root/'ext/uri/uri_parser_whatwg.c').exists(), 'unexpected URI extension in older PHP'
    print('TENSEKAI_TSRM_WHATWG_NOT_PRESENT')
else:
    p=root/'ext/uri/uri_parser_whatwg.c'
    s=p.read_text()
    old='''ZEND_TLS lexbor_mraw_t lexbor_mraw = {0};
ZEND_TLS lxb_url_parser_t lexbor_parser = {0};
ZEND_TLS lxb_unicode_idna_t lexbor_idna = {0};'''
    new=r'''#ifdef ZTS
typedef struct {
    lexbor_mraw_t mraw;
    lxb_url_parser_t parser;
    lxb_unicode_idna_t idna;
} tensekai_whatwg_globals;
static ts_rsrc_id tensekai_whatwg_globals_id;

static void tensekai_whatwg_globals_ctor(void *storage)
{
    memset(storage, 0, sizeof(tensekai_whatwg_globals));
}

void tensekai_whatwg_register_globals(void)
{
    ts_allocate_id(&tensekai_whatwg_globals_id, sizeof(tensekai_whatwg_globals),
        tensekai_whatwg_globals_ctor, NULL);
}

/* Stable storage address for the lifetime of this TSRM slot; parser
 * internals may reference its arena. No memcpy or raw TLS swapping. */
#define TENSEKAI_WHATWG_G() TSRMG_BULK_STATIC(tensekai_whatwg_globals_id, tensekai_whatwg_globals *)
#define lexbor_mraw   (TENSEKAI_WHATWG_G()->mraw)
#define lexbor_parser (TENSEKAI_WHATWG_G()->parser)
#define lexbor_idna   (TENSEKAI_WHATWG_G()->idna)
#else
''' + old + '\n#endif'
    assert s.count(old)==1, 'pinned WHATWG TLS declaration changed'
    p.write_text(s.replace(old,new))
    p=root/'ext/uri/uri_parser_whatwg.h'
    s=p.read_text()
    marker='PHP_RINIT_FUNCTION(uri_parser_whatwg);'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,'#ifdef ZTS\nvoid tensekai_whatwg_register_globals(void);\n#endif\n\n'+marker))
    p=root/'ext/uri/php_uri.c'
    s=p.read_text()
    marker='static PHP_MINIT_FUNCTION(uri)\n{'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,marker+'\n#ifdef ZTS\n\ttensekai_whatwg_register_globals();\n#endif'))
    print('TENSEKAI_TSRM_WHATWG_GLOBALS_PATCH_OK')


# A completed request calls zend_fiber_shutdown(), which blocks Fiber switching.
# With detached live siblings on one OS thread, raw TLS incorrectly blocks
# those siblings and the root. Keep the guard in the owning executor globals.
# Preserve the original increments/decrements, assertions and RINIT/RSHUTDOWN.
p=root/'Zend/zend_globals.h'
s=p.read_text()
old='\tzend_fiber *active_fiber;'
assert s.count(old)==1, 'pinned executor globals changed'
p.write_text(s.replace(old,old+'\n\n#ifdef ZTS\n\tuint32_t tensekai_fiber_switch_blocking;\n#endif'))
p=root/'Zend/zend.c'
s=p.read_text()
old='\texecutor_globals->active_fiber = NULL;'
assert s.count(old)==1, 'pinned executor globals constructor changed'
p.write_text(s.replace(old,old+'\n#ifdef ZTS\n\texecutor_globals->tensekai_fiber_switch_blocking = 0;\n#endif'))
p=root/'Zend/zend_fibers.c'
s=p.read_text()
old='ZEND_TLS uint32_t zend_fiber_switch_blocking = 0;'
assert s.count(old)==1, 'pinned Fiber guard changed'
new='''#ifdef ZTS
#define zend_fiber_switch_blocking EG(tensekai_fiber_switch_blocking)
#else
''' + old + '\n#endif'
p.write_text(s.replace(old,new))
print('ISEKAI_TSRM_FIBER_GUARD_PATCH_OK')


# Linux fcntl usage locks are process-scoped: they cannot establish that a
# different TSRM world in this same process is no longer executing cached
# opcodes/JIT code. For the explicit immutable accelerator experiment, never
# perform an in-place shared-memory restart. A supervisor/process replacement
# is the recovery boundary. Leave stock behavior intact for all other runs.
p=root/'ext/opcache/ZendAccelerator.c'
s=p.read_text()
# Legacy OPcache is a DSO and explicitly enumerates supported web SAPIs.
# Register our real SAPI name, not a spoofed CLI/FPM name. Its private TLS
# cache must not retain the previously selected owner world. Use the normal
# upstream dynamic TSRM lookup for this DSO, without changing built-in PHP
# extensions or the PHP >=8.5 builtin OPcache path.
if version_parts < (8,5):
    allow='static const char *supported_sapis[] = {\n'
    assert s.count(allow)==1, 'legacy OPcache web SAPI allowlist changed'
    s=s.replace(allow,allow+'\t\t"tensekai",\n')
    flags={
        (8,1): '-Wno-implicit-fallthrough -DZEND_ENABLE_STATIC_TSRMLS_CACHE=1',
        (8,2): '$PHP_OPCACHE_CFLAGS -DZEND_ENABLE_STATIC_TSRMLS_CACHE=1',
        (8,3): '$PHP_OPCACHE_CFLAGS -DZEND_ENABLE_STATIC_TSRMLS_CACHE=1',
        (8,4): '-DZEND_ENABLE_STATIC_TSRMLS_CACHE=1 $JIT_CFLAGS',
    }[version_parts]
    dynamic_flags=flags.replace('-DZEND_ENABLE_STATIC_TSRMLS_CACHE=1','').strip()
    for path in (root/'ext/opcache/config.m4',root/'configure'):
        cfg=path.read_text()
        assert cfg.count(flags)==1, f'legacy OPcache DSO compiler flags changed: {path}'
        path.write_text(cfg.replace(flags,dynamic_flags))
    # The separate JIT still has an upstream fallback relocation against the
    # main TSRM TLS slot.  The static embed SDK compiles it hidden by default;
    # export the *existing* authoritative slot (no additional instance).
    # Owner/world selection already updates this slot in TSRM.c.
    header=root/'TSRM/TSRM.h'
    ts=header.read_text()
    for old,new in (
        ('#define TSRMLS_MAIN_CACHE_EXTERN() extern TSRM_TLS void *TSRMLS_CACHE TSRM_TLS_MODEL_ATTR;',
         '#define TSRMLS_MAIN_CACHE_EXTERN() extern TSRM_API TSRM_TLS void *TSRMLS_CACHE TSRM_TLS_MODEL_ATTR;'),
        ('#define TSRMLS_MAIN_CACHE_DEFINE() TSRM_TLS void *TSRMLS_CACHE TSRM_TLS_MODEL_ATTR = NULL;',
         '#define TSRMLS_MAIN_CACHE_DEFINE() TSRM_API TSRM_TLS void *TSRMLS_CACHE TSRM_TLS_MODEL_ATTR = NULL;'),
    ):
        assert ts.count(old)==1, 'legacy authoritative TSRM TLS declaration changed'
        ts=ts.replace(old,new)
    header.write_text(ts)
    print('ISEKAI_TSRM_LEGACY_OPCACHE_DSO_PATCH_OK')
old='static inline bool accel_is_inactive(void)\n{' if version_parts >= (8,3) else 'static inline int accel_is_inactive(void)\n{'
guard=r'''
#ifdef ZTS
	const char *fixed32 = getenv("TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR");
	if (fixed32 && fixed32[0] == '1' && fixed32[1] == '\0') {
		return false;
	}
#endif
'''
assert s.count(old)==1, 'pinned OPcache restart boundary changed'
# PHP 8.1/8.2 return zend SUCCESS/FAILURE, not bool. false is SUCCESS!
s=s.replace(old,old+(guard if version_parts >= (8,3) else guard.replace('return false;', 'return FAILURE;')))
# New security-patched upstream Linux restart path must be guarded directly,
# before locking; accel_is_inactive() is no longer the sole restart boundary.
restart='static bool accel_restart_begin(void)\n{'
if 'accel_restart_begin()' in s:
    assert s.count(restart)==1, 'upstream restart entry point changed'
    s=s.replace(restart,restart+guard)
else:
    assert restart not in s
p.write_text(s)
print('ISEKAI_TSRM_IMMUTABLE_OPCACHE_PATCH_OK')


# Expose a read-only metadata audit for the exact built-in ReflectionProperty.
# A constructor may rebind it, so object identity alone is not sufficient.
# Never expose opaque internals to PHP or accept dynamic property reflectors.
p=root/'ext/reflection/php_reflection.c'
s=p.read_text()
marker='/* {{{ Constructor. Throws an Exception in case the given property does not exist */'
assert s.count(marker)==1, 'pinned ReflectionProperty constructor changed'
code=r'''
PHPAPI bool tensekai_reflection_property_metadata(zend_object *obj,
    const void **scope, const void **property)
{
    if (obj->ce != reflection_property_ptr ||
        obj->handlers != &reflection_object_handlers ||
        obj->ce->default_properties_count != 2 ||
        (GC_FLAGS(obj) & IS_OBJ_WEAKLY_REFERENCED)) return false;
    reflection_object *intern = reflection_object_from_obj(obj);
    if (!intern->ptr || intern->ref_type != REF_TYPE_PROPERTY ||
        !intern->ce || !Z_ISUNDEF(intern->obj)) return false;
    property_reference *ref = intern->ptr;
    if (!ref->prop || !ref->unmangled_name) return false;
    zval *name = &obj->properties_table[0], *cls = &obj->properties_table[1];
    if (Z_TYPE_P(name) != IS_STRING || Z_TYPE_P(cls) != IS_STRING ||
        !zend_string_equals(Z_STR_P(name), ref->unmangled_name) ||
        !zend_string_equals(Z_STR_P(cls), ref->prop->ce->name)) return false;
    if (obj->properties) {
        zval *v;
        ZEND_HASH_FOREACH_VAL(obj->properties, v) {
            if (Z_TYPE_P(v) != IS_INDIRECT ||
                (Z_INDIRECT_P(v) != name && Z_INDIRECT_P(v) != cls)) return false;
        } ZEND_HASH_FOREACH_END();
    }
    *scope = intern->ce;
    *property = ref->prop;
    return true;
}
'''
p.write_text(s.replace(marker,code+'\n'+marker))
print('ISEKAI_REFLECTION_METADATA_AUDIT_PATCH_OK')


# PHP 8.5 moved SPL autoload state into raw thread-local variables.
# Detached TSRM worlds on the same OS thread otherwise overwrite each
# other's autoload registry and free it from the wrong Zend heap at RSHUTDOWN.
# Preserve stock registration, ordering, callback ownership and shutdown.
p=root/'ext/spl/php_spl.c'
s=p.read_text()
old='''ZEND_TLS zend_string *spl_autoload_extensions;
ZEND_TLS HashTable *spl_autoload_functions;'''
new_registry=(root/'Zend/zend_autoload.c').is_file()
if new_registry:
    assert version_parts >= (8,6), 'unexpected registry implementation'
    old='ZEND_TLS zend_string *spl_autoload_extensions;'
    assert 'ZEND_TLS HashTable *spl_autoload_functions;' not in s
new=r'''#ifdef ZTS
typedef struct {
    zend_string *extensions;
    HashTable *functions;
} tensekai_spl_globals;
static ts_rsrc_id tensekai_spl_globals_id;
static void tensekai_spl_globals_ctor(void *storage)
{
    memset(storage, 0, sizeof(tensekai_spl_globals));
}
#define TENSEKAI_SPL_G() TSRMG_BULK(tensekai_spl_globals_id, tensekai_spl_globals *)
#define spl_autoload_extensions (TENSEKAI_SPL_G()->extensions)
#define spl_autoload_functions (TENSEKAI_SPL_G()->functions)
#else
''' + old + '\n#endif'
if new_registry:
    new=new.replace('    HashTable *functions;\n','').replace('#define spl_autoload_functions (TENSEKAI_SPL_G()->functions)\n','')
assert s.count(old)==1, 'pinned SPL TLS declarations changed'
s=s.replace(old,new)
marker='PHP_MINIT_FUNCTION(spl)\n{'
assert s.count(marker)==1, 'pinned SPL MINIT changed'
p.write_text(s.replace(marker,marker+'''
#ifdef ZTS
    ts_allocate_id(&tensekai_spl_globals_id, sizeof(tensekai_spl_globals),
        tensekai_spl_globals_ctor, NULL);
#endif
'''))
print('ISEKAI_TSRM_SPL_AUTOLOAD_GLOBALS_PATCH_OK')

# PHP 8.6 moved the raw callback table from SPL to Zend. Restore ownership by
# the already isolated executor globals (ordinary non-ZTS remains unchanged).
if new_registry:
    p=root/'Zend/zend_globals.h';s=p.read_text()
    marker='\tzend_fiber *active_fiber;'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,marker+'\n#ifdef ZTS\n\tHashTable *tensekai_class_autoload_functions;\n#endif'))
    p=root/'Zend/zend.c';s=p.read_text()
    marker='\texecutor_globals->active_fiber = NULL;'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,marker+'\n#ifdef ZTS\n\texecutor_globals->tensekai_class_autoload_functions = NULL;\n#endif'))
    p=root/'Zend/zend_autoload.c';s=p.read_text()
    marker='ZEND_TLS HashTable *zend_class_autoload_functions;'
    assert s.count(marker)==1, 'new registry storage changed'
    p.write_text(s.replace(marker,'#ifdef ZTS\n#include "zend_globals.h"\n#define zend_class_autoload_functions EG(tensekai_class_autoload_functions)\n#else\n'+marker+'\n#endif'))
    print('ISEKAI_ZEND_AUTOLOAD_GLOBALS_PATCH_OK')

# PHP 8.6 allocator and scanner moved to OS-thread TLS. Retain the previous
# Zend fast-offset TSRM representation for multiple independent worlds.
if version_parts >= (8,6):
    p=root/'Zend/zend_alloc.c';s=p.read_text()
    old="""static int alloc_globals_id;
static TSRM_TLS TSRM_TLS_MODEL_ATTR zend_alloc_globals alloc_globals;
static void *alloc_globals_tls_addr(void) { return &alloc_globals; }
#else
static zend_alloc_globals alloc_globals;
#endif
#define AG(v) (alloc_globals.v)"""
    new="""static int alloc_globals_id;
static size_t alloc_globals_offset;
#define AG(v) ZEND_TSRMG_FAST(alloc_globals_offset, zend_alloc_globals *, v)
#else
static zend_alloc_globals alloc_globals;
#define AG(v) (alloc_globals.v)
#endif"""
    assert s.count(old)==1
    s=s.replace(old,new)
    old='ts_allocate_tls_id(&alloc_globals_id, alloc_globals_tls_addr, sizeof(zend_alloc_globals), (ts_allocate_ctor) alloc_globals_ctor, (ts_allocate_dtor) alloc_globals_dtor);'
    new='if (!ts_allocate_fast_id(&alloc_globals_id, &alloc_globals_offset, sizeof(zend_alloc_globals), (ts_allocate_ctor) alloc_globals_ctor, (ts_allocate_dtor) alloc_globals_dtor)) abort();'
    assert s.count(old)==1
    p.write_text(s.replace(old,new)+'\n#ifdef ZTS\nsize_t zend_mm_globals_size(void) { return sizeof(zend_alloc_globals); }\n#endif\n')
    p=root/'Zend/zend_alloc.h';s=p.read_text();marker='ZEND_API zend_mm_heap *zend_mm_get_heap(void);'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,marker+'\n#ifdef ZTS\nsize_t zend_mm_globals_size(void);\n#endif'))
    p=root/'Zend/zend_globals_macros.h';s=p.read_text()
    start=s.index('/* Language Scanner */');end=s.index('/* INI Scanner */',start)
    assert 'TSRM_TLS_MODEL_ATTR' in s[start:end]
    p.write_text(s[:start]+"""/* Language Scanner */
#ifdef ZTS
#define LANG_SCNG(v) ZEND_TSRMG_FAST(language_scanner_globals_offset, zend_php_scanner_globals *, v)
extern ZEND_API ts_rsrc_id language_scanner_globals_id;
extern ZEND_API size_t language_scanner_globals_offset;
#else
extern ZEND_API zend_php_scanner_globals language_scanner_globals;
#define LANG_SCNG(v) (language_scanner_globals.v)
#endif


"""+s[end:])
    for filename in ('Zend/zend_language_scanner.l','Zend/zend_language_scanner.c'):
        p=root/filename;s=p.read_text()
        old="""ZEND_API ts_rsrc_id language_scanner_globals_id;
# ifdef ZEND_WIN32
TSRM_TLS zend_php_scanner_globals language_scanner_globals;
# else
ZEND_API TSRM_TLS TSRM_TLS_MODEL_ATTR zend_php_scanner_globals language_scanner_globals;
# endif"""
        assert s.count(old)==1
        p.write_text(s.replace(old,'ZEND_API ts_rsrc_id language_scanner_globals_id;\nZEND_API size_t language_scanner_globals_offset;'))
    p=root/'Zend/zend.c';s=p.read_text()
    old='static void *language_scanner_globals_tls_addr(void) { return &language_scanner_globals; }'
    assert s.count(old)==1
    s=s.replace(old,'').replace('/* ts_allocate_tls_id takes a callback so each thread resolves its own block.\n * A plain &language_scanner_globals would capture only the registering thread\'s address. */','')
    old='ts_allocate_tls_id(&language_scanner_globals_id, language_scanner_globals_tls_addr, sizeof(zend_php_scanner_globals), (ts_allocate_ctor) php_scanner_globals_ctor, NULL);'
    new='if (!ts_allocate_fast_id(&language_scanner_globals_id, &language_scanner_globals_offset, sizeof(zend_php_scanner_globals), (ts_allocate_ctor) php_scanner_globals_ctor, NULL)) abort();'
    assert s.count(old)==1
    p.write_text(s.replace(old,new))
    p=root/'main/main.c';s=p.read_text()
    marker='TSRM_ALIGNED_SIZE(sizeof(zend_ini_scanner_globals)) +'
    assert s.count(marker)==1
    p.write_text(s.replace(marker,'TSRM_ALIGNED_SIZE(sizeof(zend_php_scanner_globals)) +\n\t\tTSRM_ALIGNED_SIZE(zend_mm_globals_size()) +\n\t\t'+marker))
    print('TENSEKAI_TSRM_ALLOCATOR_SCANNER_OWNERSHIP_PATCH_OK')
