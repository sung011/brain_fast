"""빈 PostgreSQL에 앱 테이블을 만든다.

서버가 켜질 때는 실행하지 않는다. 배포 직후 한 번만 실행한다.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db import Base, engine
from models.medicalTermsModel import MedicalTermsModel  # noqa: F401
from models.popupModel import PopupModel  # noqa: F401
from models.qaModel import QaMessageModel, QaThreadModel  # noqa: F401
from models.reviewNodeModel import ReviewNodeModel  # noqa: F401
from models.signupEmailCodeModel import SignupEmailCodeModel  # noqa: F401
from models.studyModel import StudyModel  # noqa: F401
from models.userModel import UserModel  # noqa: F401
from models.userRecoveryAnswerModel import UserRecoveryAnswerModel  # noqa: F401


def main() -> None:
    Base.metadata.create_all(engine)
    names = sorted(Base.metadata.tables)
    print("schema ready:", ", ".join(names))


if __name__ == "__main__":
    main()
