# 같은 ID를 다시 조회하면 데이터베이스도 다시 읽을까?

[#85](https://github.com/DDINGJOO/JJAM-TONG/issues/85)에서 합성 저장소의 같은 행을 조회했다. Hibernate 세션이 관리하는 객체 집합을 영속성 문맥이라고 한다. 세션을 직접 열어 유지하자 트랜잭션을 커밋한 뒤에도 같은 객체가 남았다. 다음 트랜잭션에서 같은 ID를 조회해도 추가 읽기가 없었다. 문맥을 비우거나 세션을 바꾸면 다시 읽었다.

[실행기](ContextProbe.java)는 저장소 인터페이스에서 메서드를 선언한 곳과 실행 시 생성된 Spring Data의 자바 동적 프록시를 각각 확인한다. `findById`는 상위 인터페이스인 `CrudRepository`에서 상속했고 `findBySection`은 `ShelfStore`에 직접 선언했다. 프록시 호출만으로 읽기 횟수를 추정할 수 없다.

| 구간 | 확인한 동작 | Hibernate 문장 준비 횟수 | 자바 데이터베이스 연결 API(JDBC)의 executeQuery 완료 횟수 |
| --- | --- | ---: | ---: |
| cold | 첫 트랜잭션에서 ID로 조회 | 1 | 1 |
| repeat | 같은 ID로 재조회해 같은 객체 반환 | 0 | 0 |
| accessor | 직접 작성한 getSection 호출 | 0 | 0 |
| private | sameId로 생성 접근자와 비공개 메서드를 거친 결과 확인 | 0 | 0 |
| next_tx | 같은 세션의 두 번째 트랜잭션에서 같은 객체 반환 | 0 | 0 |
| declared | 같은 객체를 구역으로 조회 | 1 | 1 |
| cleared | 문맥을 비운 뒤 ID로 조회해 새 객체 반환 | 1 | 1 |
| new_session | 새 세션의 세 번째 트랜잭션에서 새 객체 반환 | 1 | 1 |
| new_repeat | 새 세션에서 같은 ID로 재조회 | 0 | 0 |

## 재현 조건

저장소 루트에서 실행한다. 첫 명령은 [정답표](oracle.py)와 [반례](test_oracle.py)를 확인한다. 두 번째 명령에는 이 작업 폴더의 비공개 합성 입력 `.local/verification/runtime85`, macOS의 Corretto 21.0.11, 기존 Gradle 캐시가 필요하다. 입력이 없거나 지문이 다르면 실행 결과를 인정하지 않는다.

```sh
/usr/bin/python3 -B -m unittest experiments.jpa_context.test_oracle
/usr/bin/python3 -B -m experiments.jpa_context.check
```

[입력 검사기](check.py)는 shelf-1의 입력 명세를 고정하고 소스 지문, 측정기와 라이브러리 34개의 지문을 확인한다. 다시 컴파일한 클래스 세 개를 기존 클래스 및 shelf.jar 안의 바이트와 대조한다. 별도 자바 프로세스에서 Spring Data JPA 3.4.5와 Hibernate 6.6.13.Final을 사용한다. JPA는 자바 객체를 데이터베이스에 저장하고 조회하는 표준이다. H2 2.2.224 메모리 데이터베이스에 합성 행을 먼저 저장하고 2차 캐시는 끈다. 표에는 준비 작업과 커밋을 제외한 구간별 차이만 담았다.

접근자와 비공개 메서드는 개별 실행 기록을 수집하지 않았다. 읽기 0회로 메서드가 실행되지 않았다고 판단할 수 없다. 이 결과는 명시적으로 유지한 세션에 한정된다. Spring이 트랜잭션마다 문맥을 관리하는 경우와 운영 데이터베이스의 동작은 검증하지 않았다.
