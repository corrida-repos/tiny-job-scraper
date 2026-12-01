import json
import unittest
from pathlib import Path
from pm_scraper.data_boards import DataFetcher
from pm_scraper.data_roles import DataRoles
from pm_scraper.fetchers import Fetcher
from pm_scraper.filtering import Screener
from pm_scraper.http import FetchError

CFG=json.loads((Path(__file__).resolve().parents[1]/'tests/fixtures/criteria.json').read_text())

class Pages:
 def __init__(self,pages):self.pages=pages;self.calls=[]
 def text(self,url,**kwargs):
  self.calls.append(url)
  value=self.pages[url]
  if isinstance(value,Exception):raise value
  return value

class CoverageRepairsTests(unittest.TestCase):
 def fetch(self,http,source,details=250):
  return Fetcher(http,Screener(CFG),max_details=details).fetch({'id':'x','name':'Example','source':source})
 def test_html_follows_configured_pagination_path_on_listing_host(self):
  start = 'https://example.org/careers/jobs/'
  second = start + 'page/2/'
  first_page = (
   '<a href="/job/1">Engineer</a>'
   '<a href="/careers/jobs/page/2/">Next</a>'
   '<a href="https://other.invalid/careers/jobs/page/3/">Other host</a>'
   '<a href="/other/careers/jobs/page/3/">Other path</a>'
  )
  http = Pages({start: first_page, second: '<a href="/job/2">Engineer</a>'})
  result = self.fetch(http, {
   'adapter': 'html', 'listing_url': start, 'job_pattern': '/job/',
   'page_pattern': '/careers/jobs/page/[0-9]+/$',
   'page_path_pattern': '/careers/jobs/page/[0-9]+',
  })
  self.assertTrue(result.complete)
  self.assertEqual(result.discovered, 2)
  self.assertEqual(http.calls, [start, second])

 def test_exact_reads_the_embedded_inventory_and_flags_duplicate_ids(self):
  start = 'https://www.exact.com/careers/vacancies'
  company = {'id': 'exact', 'name': 'Exact', 'careers_url': start, 'source': {'adapter': 'exact_jobs'}}
  vacancy = {'id': 42, 'title': 'Office Assistant', 'url': '/careers/vacancies/A42-office-assistant'}
  for rows, complete in [([vacancy], True), ([vacancy, vacancy], False)]:
   with self.subTest(complete=complete):
    page = f'<script>const allVacancies = {json.dumps(rows)}; const filters = [];</script>'
    result = DataFetcher(Pages({start: page}), DataRoles()).fetch(company)
    self.assertEqual(result.complete, complete)
    self.assertEqual(result.discovered, 1)

 def test_namecheap_public_pages_reconcile_total_and_ignore_internal_next_url(self):
  def page(current,rows):return '<script>window.openingsData = '+json.dumps({'jobs':{'data':rows,'current_page':current,'last_page':2,'total':2,'next_page_url':'http://private.invalid/openings?page=2'}})+'</script>'
  row=lambda i:{'jobid':str(i),'title':'Software Engineer'}
  http=Pages({'https://example.org/careers/openings/?page=1':page(1,[row(1)]),'https://example.org/careers/openings/?page=2':page(2,[row(2)])})
  result=self.fetch(http,{'adapter':'namecheap','base':'https://example.org'})
  self.assertTrue(result.complete);self.assertEqual(result.discovered,2)
  self.assertTrue(all(url.startswith('https://example.org/') for url in http.calls))
 def test_namecheap_repeated_page_is_not_complete(self):
  body='<script>window.openingsData = '+json.dumps({'jobs':{'data':[{'jobid':'1','title':'Engineer'}],'current_page':1,'last_page':2,'total':2}})+'</script>'
  http=Pages({f'https://example.org/careers/openings/?page={i}':body for i in (1,2)})
  result=self.fetch(http,{'adapter':'namecheap','base':'https://example.org'})
  self.assertFalse(result.complete);self.assertEqual(result.status,'pagination_error')
 def test_sitemap_detail_fields_and_lastmod_never_becomes_posting_date(self):
  url='https://example.org/job/Porto-Project-Manager/123'
  sitemap=f'<urlset><url><loc>{url}</loc><lastmod>2026-10-21</lastmod></url></urlset>'
  detail='<link rel="canonical" href="'+url+'"><span itemprop="title">Project Manager</span><span itemprop="description">Manage delivery, stakeholders and risks across multiple complex projects with our team.</span>'
  http=Pages({'https://example.org/sitemap.xml':sitemap,url:detail})
  result=self.fetch(http,{'adapter':'sitemap','sitemap_url':'https://example.org/sitemap.xml','job_pattern':'/job/'})
  self.assertTrue(result.complete);self.assertEqual(result.discovered,1);self.assertTrue(result.jobs[0].detail_ok)
  self.assertIsNone(result.jobs[0].posted_at);self.assertEqual(result.jobs[0].title,'Project Manager')
 def test_sitemap_blocked_detail_and_detail_cap_remain_visible(self):
  url='https://example.org/job/Project-Manager/123'
  sitemap=f'<urlset><url><loc>{url}</loc></url></urlset>'
  source={'adapter':'sitemap','sitemap_url':'https://example.org/sitemap.xml','job_pattern':'/job/'}
  http=Pages({'https://example.org/sitemap.xml':sitemap,url:FetchError('HTTP 403','blocked')})
  result=self.fetch(http,source)
  self.assertFalse(result.complete);self.assertIn('403',result.jobs[0].metadata['detail_error'])
  self.assertFalse(self.fetch(http,source,details=0).complete)
 def test_sitemap_rejects_cross_host_index(self):
  http=Pages({'https://example.org/sitemap.xml':'<sitemapindex><sitemap><loc>https://other.invalid/map.xml</loc></sitemap></sitemapindex>'})
  result=self.fetch(http,{'adapter':'sitemap','sitemap_url':'https://example.org/sitemap.xml','job_pattern':'/job/'})
  self.assertFalse(result.complete);self.assertEqual(len(http.calls),1)
 def test_sitemap_reads_job_title_from_plural_jobs_path(self):
  sitemap = 'https://example.org/sitemap.xml'
  url = 'https://example.org/jobs/project-manager-123'
  posting = {'@type': 'JobPosting', 'url': url, 'title': 'Project Manager',
             'description': 'Coordinate project delivery and manage stakeholder expectations across complex projects.'}
  http = Pages({
   sitemap: f'<urlset><url><loc>{url}</loc></url></urlset>',
   url: f'<script type="application/ld+json">{json.dumps(posting)}</script>',
  })
  result = self.fetch(http, {'adapter': 'sitemap', 'sitemap_url': sitemap,
                            'job_pattern': '^/jobs/', 'detail_kind': 'jobposting'})
  self.assertTrue(result.complete)
  self.assertEqual([job.title for job in result.jobs], ['Project Manager'])

 def test_sitemap_parses_verified_jobposting_and_rejects_unrelated_schema(self):
  url='https://example.org/careers/job/123-project-manager-portugal'
  sitemap=f'<urlset><url><loc>{url}</loc></url></urlset>'
  node={'@type':'JobPosting','title':'Project Manager','url':url,'description':'Coordinate delivery and stakeholder expectations across complex projects and maintain risk registers.','datePosted':'2026-10-20'}
  source={'adapter':'sitemap','sitemap_url':'https://example.org/sitemap.xml','job_pattern':'/careers/job/','detail_kind':'jobposting'}
  http=Pages({'https://example.org/sitemap.xml':sitemap,url:'<script type="application/ld+json">'+json.dumps(node)+'</script>'})
  result=self.fetch(http,source);self.assertTrue(result.complete);self.assertEqual(result.jobs[0].date_kind,'original_posted')
  node['url']='https://example.org/careers/job/999-unrelated'
  http.pages[url]='<script type="application/ld+json">'+json.dumps(node)+'</script>'
  self.assertFalse(self.fetch(http,source).complete)
 def test_cocus_employer_fallback_does_not_claim_complete_inventory(self):
  http=Pages({'https://talent.sage.hr/board/vacancies':FetchError('HTTP 403','blocked'),'https://example.org/careers':'<a href="https://talent.sage.hr/jobs/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee">Engineer</a><a href="https://talent.sage.hr/jobs/11111111-2222-3333-4444-555555555555">Submit open application</a>'})
  result=self.fetch(http,{'adapter':'cocus','listing_url':'https://talent.sage.hr/board/vacancies','job_pattern':'/jobs/','fallback_url':'https://example.org/careers'})
  self.assertFalse(result.complete);self.assertEqual(result.status,'partial');self.assertEqual(result.discovered,1)

 def test_continental_empty_page_gets_one_uncached_retry(self):
  class Directory:
   def __init__(self):self.refresh=[]
   def text(self,url,**kwargs):
    self.refresh.append(kwargs.get('refresh',False))
    return '<a href="/en/detail-page/job-detail/engineer">Engineer</a>' if kwargs.get('refresh') else '<html><main>All jobs at a glance</main></html>'
  http=Directory()
  result=self.fetch(http,{'adapter':'html','kind':'continental','listing_url':'https://example.org/en/a-z-liste/','job_pattern':'/en/detail-page/job-detail/'})
  self.assertTrue(result.complete);self.assertEqual(result.discovered,1);self.assertEqual(http.refresh,[False,True])
 def test_continental_repeated_empty_page_still_fails(self):
  class Directory:
   def __init__(self):self.calls=0
   def text(self,url,**kwargs):self.calls+=1;return '<html><main>All jobs at a glance</main></html>'
  http=Directory()
  result=self.fetch(http,{'adapter':'html','kind':'continental','listing_url':'https://example.org/en/a-z-liste/','job_pattern':'/en/detail-page/job-detail/'})
  self.assertFalse(result.complete);self.assertEqual(http.calls,2)
