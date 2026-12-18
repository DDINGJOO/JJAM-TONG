# JJAM-TONG 제품 코드

고객 애플리케이션에 적용할 Java 라이브러리는 [sdk/java](sdk/java/)에서 찾을 수 있다. [분석기](analyzers/java/)는 소스에서 호출 후보를 추출하고, [수집기](collectors/)는 GitHub와 실행 기록에서 근거를 가져온다. [저장소](platform/evidence/)는 빌드별 근거를 구분해 보관한다.

저장소 루트에서 다음 명령으로 [웹 서버](apps/web/)의 실행 옵션을 확인한다. PostgreSQL 연결 패키지인 psycopg가 필요하다.

```sh
python3 -m jjamtong.apps.web --help
```

[조회 화면과 연동 도구](tools/)가 공유하는 계약과 판정 로직은 [packages](packages/)에 있다. 예를 들어 [워크로드 판정](packages/workload.py)은 실행 대상의 식별자와 접근 권한, 조회 시점을 검사한다.

새 기능은 담당 모듈과 관련 시험을 함께 수정한다. 여러 모듈의 동작은 [통합 시험](../tests/)에서 검증한다. [설계와 측정 기록](../docs/) 및 [실험과 합성 예제](../experiments/)는 제품 밖에서 관리한다. 합성 웹 예제는 저장소 루트에서 `python3 -m experiments.web_preview`로 실행한다.
