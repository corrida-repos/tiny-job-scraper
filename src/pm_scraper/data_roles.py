"""Portugal data-role screening. Unknown conditions stay visible in the report."""
import re
from .htmlutil import norm
from .models import parse_date, utcnow
from .residence import foreign_posting_location, incompatible_residence

ROLE = re.compile(r'\b(?:data(?:base)?(?: [\w-]+){0,3} (?:engineer|architect)|analytics engineer|(?:lakehouse|etl|elt|pyspark|celonis|aws glue|big data|data integration|data pipeline) (?:developer|engineer|architect)|(?:cloud|solutions?|aws) architect|(?:engenheir[oa]|arquitet[oa]|programador) (?:de |de integracao de )?dados)\b')
GENERIC = re.compile(r'\b(?:software|platform|infrastructure|integration|cloud|backend) engineer\b')
DELIVERY = re.compile(r'\b(?:build\w*|implement\w*|design\w*|develop\w*|maintain\w*|operat\w*|constru\w*)\b[^.\n]{0,100}\b(?:data (?:pipelines?|platforms?|infrastructure|integration)|etl|elt|lakehouse|data lakes?|pipelines? de dados)\b')
SKILLS = ('AWS Glue', 'Apache Iceberg', 'PySpark', 'AWS', 'Terraform', 'Athena', 'S3', 'Celonis', 'ETL', 'Python', 'SQL')
PT = r'\b(?:portugal|porto|lisbon|lisboa|braga|coimbra|aveiro)\b'
MONEY = r'(?:€\s*|EUR\s*)(\d{2,3}(?:[., ]\d{3}|\s?[kK]))'
BASE = re.compile(r'\b(?:annual base salary|base salary|salario base anual)\b', re.I)


def local_salary(job):
    """Only use explicit annual base evidence attributable to the PT location."""
    country_codes = {norm(value) for value in job.countries if value}
    location_is_pt = bool(re.fullmatch(r'(?:remote[, -]*)?(?:portugal|porto|lisboa|lisbon)(?:[ ,(-]*remote[)]?)?', norm(job.location)))
    if country_codes:
        location_is_pt = country_codes <= {'pt', 'prt', 'portugal'}
    salary = job.salary if isinstance(job.salary, dict) else {}
    value = salary.get('value')
    if location_is_pt and salary.get('currency') == 'EUR' and isinstance(value, dict) and value.get('unitText') == 'YEAR':
        low = value.get('minValue', value.get('value'))
        high = value.get('maxValue', value.get('value'))
        if isinstance(low, (float, int)) and isinstance(high, (float, int)) and 0 < low <= high:
            return low, high
    for line in job.description.splitlines():
        if re.search(r'up to|maximum|total (?:pay|compensation)|depending on (?:country|location)|\bOTE\b', line, re.I):
            continue
        if not BASE.search(line) or not re.search(r'annual|per year|/year|anual|por ano', line, re.I):
            continue
        if not re.search(PT, norm(line)) and not location_is_pt:
            continue
        if re.search(r'global|worldwide|total compensation|on.target earnings|\bOTE\b|\b(?:US|UK|Germany|Spain)\b', line, re.I):
            continue
        amounts = re.findall(MONEY, line, re.I)
        # Ranges may omit the second currency symbol.
        if amounts:
            tail = re.search(MONEY + r'\s*(?:-|–|to)\s*(?:€|EUR)?\s*(\d{2,3}(?:[., ]\d{3}|\s?k))', line, re.I)
            values = [int(re.sub(r'[^0-9]', '', a)) * (1000 if 'k' in a.lower() else 1) for a in (tail.groups() if tail else amounts)]
            return min(values), max(values)
    return None


class DataRoles:
    def family(self, title):
        title = norm(title)
        if re.search(r'\b(?:manager|director|chief|head of|internship|estagio|staff|principal|temporary|freelance|fixed.term|contractor|presales|pre.sales)\b', title):
            return False
        return bool(ROLE.search(title) or GENERIC.search(title))

    def evaluate(self, job):
        title, text, loc = map(norm, (job.title, job.description, job.location))
        needs_scope = not ROLE.search(title) or bool(re.search(r'analytics engineer|solutions? architect|cloud architect', title))
        if not self.family(title) or needs_scope and not DELIVERY.search(text):
            return None
        if re.search(r'(?:not remote|no remote work|cannot work remotely|requires? relocation|must relocate|fixed.term|temporary project|independent contractor|contrato de prestacao de servicos)', text):
            return None
        if re.search(r'\b(?:main focus|primary responsibility)\b.{0,50}(?:dashboards|reporting)', text):
            return None
        expiry = parse_date(job.valid_through)
        if expiry and expiry <= utcnow():
            return None
        countries = {norm(c) for c in job.countries if c}
        portugal = bool(countries & {'pt', 'prt', 'portugal'} or re.search(PT, loc) or re.search(r'remote (?:from|within|in) portugal', text))
        if (countries and not countries & {'pt', 'prt', 'portugal'}) or (not portugal and foreign_posting_location(loc)):
            return None
        if incompatible_residence(job.description, ['Portugal', 'Lisbon', 'Lisboa', 'Porto', 'Braga']) or re.search(r'excluding portugal|except portugal|cannot hire in portugal', text):
            return None
        if re.search(r'\b(?:on.?site only|fully on.?site|freelance only|b2b only|fixed.term contract|contrato a termo certo)\b', text+' '+loc) or norm(job.workplace) in ('onsite','on-site'):
            return None
        years = re.search(r'(?:(?:minimum (?:of )?|at least |requires? )(\d+)\+? years|(?<!\d)(\d+)\+? years (?:of )?(?:professional |relevant |data engineering )?experience (?:required|is required))', text)
        minimum = int(next(filter(None, years.groups()))) if years else None
        if minimum is not None and minimum > 4:
            return None
        remote = norm(job.workplace) == 'remote' or bool(re.search(r'\bremote\b', loc) or re.search(r'fully remote|remote (?:from|within|in) portugal', text))
        salary = local_salary(job)
        if salary and salary[1] < 55000:
            return None
        common = []
        if not job.detail_ok or job.metadata.get('application_requirements_checked') is False:
            common.append('full requirements')
        if not portugal:
            common.append('Portugal eligibility')
        if not remote:
            common.append('remote arrangement')
        if not re.search(r'permanent (?:employment|contract|role|position)|indefinite (?:employment|contract)|contrato sem termo', text):
            common.append('indefinite employment')
        if re.search(r'(?:(?:fluent|proficient|native) (?:in )?(?:german|french|dutch)|(?:german|french|dutch) (?:is )?(?:mandatory|required))', text):
            return None
        if not DELIVERY.search(text) or re.search(r'\bsenior\b|architect', title) and minimum is None:
            common.append('responsibilities and experience level')
        if minimum is None and (not re.search(r'\bmid(?:dle)?[- ]?level|\bintermediate|\bassociate|\bmedior', title+' '+text) and not re.search(r'\b[1-4]\+? years (?:of )?(?:relevant |professional |data engineering )?experience', text)):
            if 'responsibilities and experience level' not in common:
                common.append('experience level')
        if salary and salary[0] >= 80000:
            return self.result(job, common, '€80k route', salary)
        missing = common.copy()
        if not salary or salary[0] < 55000:
            missing.append('Portugal base salary')
        if not re.search(r'full.time|tempo inteiro', text):
            missing.append('full-time')
        if not re.search(r'health insurance|medical insurance|seguro de saude', text):
            missing.append('health insurance')
        if re.search(r'(?:office|on.site).{0,30}(?:every week|weekly|[1-5] days? (?:a|per) week)|(?:[1-5] days? (?:a|per) week).{0,30}(?:office|on.site)|mandatory on.call rotation', text):
            return None
        checks = {
            'office attendance': r'no (?:mandatory |required )?office (?:visits|attendance)|no office attendance required',
            'travel': r'no (?:business )?travel (?:is )?required|up to (?:four|[1-4]) weeks (?:of )?travel per year',
            'team time zone': r'(?:team|working hours).{0,35}(?:\b(?:cet|cest|wet|west)\b|utc[+-][012]\b)',
            'work–life balance': r'no on.call.{0,80}no (?:overtime|out.of.hours)',
        }
        missing.extend(label for label, pattern in checks.items() if not re.search(pattern, text))
        # Never infer a corporate origin or Glassdoor score from the location of a job.
        if job.metadata.get('known_recommendation', 100) <= 40:
            return None
        if not job.metadata.get('standard_origin_verified'):
            missing.append('employer origin')
        if not re.search(r'flexible (?:working )?hours', text) or not re.search(r'uninterrupted (?:leave|holidays)|disconnect (?:during|on) (?:leave|holiday)', text):
            missing.append('team hours, autonomy and leave practices')
        return self.result(job, missing, 'standard route', salary)

    def result(self, job, missing, route, salary):
        skills = [s for s in SKILLS if re.search(r'\b'+re.escape(s)+r'\b', job.description, re.I)]
        return {'unknown': missing, 'route': route, 'skills': skills, 'salary': salary}
