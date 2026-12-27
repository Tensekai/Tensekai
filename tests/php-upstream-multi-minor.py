#!/usr/bin/env python3
import importlib.util,pathlib
spec=importlib.util.spec_from_file_location('upstream',pathlib.Path(__file__).resolve().parents[1]/'scripts/php-upstream-discover.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
supported=m.supported_minors({'8':{'supported_versions':['8.3','8.4','8.5','8.6','8.7']},'9':{'supported_versions':['9.0']}})
published={'runtime-php-8.5.14','runtime-php-8.4.29-core-0.3.0'}
assert m.decide('8.7.0','8.7',supported,published,None)==('new-minor-review',None)
assert m.decide('9.0.0','9.0',supported,published,None)==('new-minor-review',None)
assert m.decide('8.1.34','8.1',supported,published,{'automatic':False})==('archival',None)
assert m.decide('8.3.38','8.3',supported,published,{'automatic':False})==('awaiting-qualified-baseline',None)
assert m.decide('8.5.14','8.5',supported,published,{'automatic':True,'keys':['abc'],'baseline_tag':'runtime-php-8.5.14'})[0]=='published'
assert m.decide('8.5.15','8.5',supported,published,{'automatic':True,'keys':['abc'],'baseline_tag':'runtime-php-8.5.14'})==('eligible-patch','runtime-php-8.5.14')
assert m.decide('8.4.30','8.4',supported,published,{'automatic':True,'keys':['abc'],'baseline_tag':'runtime-php-8.4.29-core-0.3.0'})==('eligible-patch','runtime-php-8.4.29-core-0.3.0')
assert m.decide('8.6.2','8.6',supported,published,{'automatic':True,'keys':['abc'],'baseline_tag':'runtime-php-8.5.14'})==('awaiting-qualified-baseline',None)
print('PHP_UPSTREAM_MULTI_MINOR_DISCOVERY_OK')

assert m.requires_review('8.7.0','new-minor-review',None)
assert m.requires_review('8.6.2','awaiting-qualified-baseline',{'qualified_candidate_version':'8.6.1'})
assert not m.requires_review('8.6.1','awaiting-qualified-baseline',{'qualified_candidate_version':'8.6.1'})
assert not m.requires_review('8.1.34','archival',{'qualified_candidate_version':'8.1.34'})
assert not m.requires_review('8.5.15','eligible-patch',{'qualified_candidate_version':'8.5.14'})
print('PHP_UPSTREAM_REVIEW_POLICY_OK')
