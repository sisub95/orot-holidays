"""오롯 공휴일 수집: 한국천문연구원 특일정보(공휴일 정보 조회) → holidays.json

깃허브 자동 실행(.github/workflows/update.yml)이 매일 한국 시간 새벽 4시에 돌린다.
- 범위: 올해 ~ 2년 뒤
- 인증키: 환경변수 HOLIDAY_API_KEY (깃허브 Secrets에만 보관)
- 실패·형식 이상·공휴일 수 급감이면 오류로 끝냄 → 기존 holidays.json 유지, 배포 안 함
- 바뀐 게 있을 때만 holidays.json을 새로 씀
"""
import datetime, json, os, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

URL = 'https://apis.data.go.kr/B090041/openapi/service/SpcdeInfoService/getRestDeInfo'
OUT = 'holidays.json'
KST = datetime.timezone(datetime.timedelta(hours=9))
MIN_THIS_YEAR = 10      # 올해 공휴일이 이보다 적으면 자료 이상으로 본다 (보통 15~20일)
MAX_DROP = 0.3          # 이미 있던 해의 공휴일 수가 30% 넘게 줄면 중단


class Stop(Exception):
    """배포를 멈춰야 하는 경우"""


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode('utf-8')


def parse_body(body):
    """응답 → (결과코드, 메시지, 항목 목록). JSON(_type=json)과 XML(공식 기본 형식) 둘 다 읽음"""
    if body.lstrip().startswith('<'):
        root = ET.fromstring(body)
        if root.tag == 'OpenAPI_ServiceResponse':                     # 공공데이터포털 관문 오류 (인증키 등)
            return (root.findtext('.//returnReasonCode') or 'ERR'), (root.findtext('.//returnAuthMsg') or root.findtext('.//errMsg')), []
        items = [{c.tag: (c.text or '') for c in it} for it in root.iter('item')]
        return root.findtext('header/resultCode'), root.findtext('header/resultMsg'), items
    res = json.loads(body)['response']
    items = (res.get('body') or {}).get('items')
    it = items.get('item', []) if isinstance(items, dict) else ([] if not items else None)
    if isinstance(it, dict):
        it = [it]
    if not isinstance(it, list):
        raise ValueError('items')
    return str(res['header'].get('resultCode')), res['header'].get('resultMsg'), it


def fetch_month(key, y, m, get=get):
    q = urllib.parse.urlencode({'ServiceKey': key, 'pageNo': 1, 'numOfRows': 50, 'solYear': y, 'solMonth': f'{m:02d}', '_type': 'json'})
    try:
        body = get(URL + '?' + q)
    except Exception as e:
        raise Stop(f'{y}-{m:02d} 요청 실패: {e}')
    try:
        code, msg, it = parse_body(body)
    except Exception:
        raise Stop(f'{y}-{m:02d} 응답 형식 이상: {body[:200]!r}')
    if str(code) != '00':
        raise Stop(f'{y}-{m:02d} API 오류 {code}: {msg}')
    out = []
    for x in it:
        if str(x.get('isHoliday')) != 'Y':
            continue
        s = str(x.get('locdate', ''))
        try:
            d = datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            raise Stop(f'날짜 형식 이상: {s!r}')
        if len(s) != 8 or (d.year, d.month) != (y, m):
            raise Stop(f'{y}-{m:02d}에 다른 달 날짜가 섞임: {s}')
        out.append((d.isoformat(), str(x.get('dateName', '')).strip()))
    return out


def collect(key, this_year, get=get):
    years = {}
    for y in range(this_year, this_year + 3):
        days = {}
        for m in range(1, 13):
            for d, n in fetch_month(key, y, m, get):
                days[d] = n if d not in days else days[d] + ' · ' + n   # 같은 날 두 이름이면 합침
        years[str(y)] = [{'date': d, 'name': days[d]} for d in sorted(days)]
    return years


def check(old_years, new_years, this_year):
    n = len(new_years.get(str(this_year), []))
    if n < MIN_THIS_YEAR:
        raise Stop(f'{this_year}년 공휴일이 {n}일뿐 (최소 {MIN_THIS_YEAR}일)')
    for y, days in new_years.items():
        before = len(old_years.get(y, []))
        if before and len(days) < before * (1 - MAX_DROP):
            raise Stop(f'{y}년 공휴일이 {before}일 → {len(days)}일로 급감')


def merge(old_years, new_years):
    """지난해 자료는 남기고, 새로 받은 해만 바꿈. 아직 발표 전이라 빈 해는 넣지 않음"""
    years = dict(old_years)
    years.update({y: v for y, v in new_years.items() if v})
    return dict(sorted(years.items()))


def run(key, path=OUT, now=None, get=get):
    """바뀌었으면 True. 멈춰야 하면 Stop"""
    now = now or datetime.datetime.now(KST)
    old = {}
    if os.path.exists(path):
        old = json.load(open(path, encoding='utf-8'))
    old_years = old.get('years', {})
    new_years = collect(key, now.year, get)
    check(old_years, new_years, now.year)
    years = merge(old_years, new_years)
    if years == old_years:
        return False
    data = {'version': 1, 'updated': now.strftime('%Y-%m-%dT%H:%M%z'), 'source': '한국천문연구원 특일정보', 'years': years}
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return True


def main():
    key = os.environ.get('HOLIDAY_API_KEY', '').strip()
    if not key:
        print('::error::인증키(HOLIDAY_API_KEY)가 없습니다. 깃허브 Settings > Secrets에 넣어 주세요.')
        return 1
    if '%' in key:                          # 'Encoding' 인증키를 넣었어도 동작하게
        key = urllib.parse.unquote(key)
    try:
        changed = run(key)
    except Stop as e:
        print(f'::error::배포 중단 (기존 파일 유지): {e}')
        return 1
    print('바뀐 공휴일 있음 → holidays.json 갱신' if changed else '바뀐 것 없음')
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        open(out, 'a').write(f'changed={"true" if changed else "false"}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
