"""Plan tasks for a profession the learner wrote in themselves.

The catalogue says which skills its professions need. For anything else nobody
has told the platform, and it does not guess. What goes into the plan is:

  1. courses that carry the profession's name;
  2. skills employers ask for in published vacancies with that name;
  3. a few skills any profession uses, to fill what is left;
  4. the steps that answer the question the platform cannot: find out what the
     profession asks for, talk to somebody in it, try it, look for a place.
"""

import re
from collections import Counter
from datetime import timedelta

from apps.common.enums import Priority

from .models import Task, TaskType

#: Useful whatever the profession, in the order they are offered.
COMMON_SKILLS = ("communication", "problem-solving", "time-management", "english")
COMMON_LEVEL = 50

#: One learning task a week, within reason at both ends.
MIN_LEARNING = 2
MAX_LEARNING = 6


def as_argument(text: str) -> str:
    """Free text made safe to store after "::" in a translation key."""
    return re.sub(r":{2,}", ":", text).strip(": ")


def build_written_in_tasks(user, name, plan, milestones) -> list[Task]:
    from apps.common.enums import ModerationStatus
    from apps.jobs.models import Vacancy
    from apps.taxonomy.career import titled_like

    argument = f"::profession={as_argument(name)}"
    query = titled_like(name)
    vacancies = (
        list(
            Vacancy.objects.filter(query, status=ModerationStatus.PUBLISHED)
            .prefetch_related("skill_links__skill")
            .order_by("-published_at")[:50]
        )
        if query is not None
        else []
    )

    limit = max(MIN_LEARNING, min(MAX_LEARNING, plan.period_days // 7))
    learning = _learning(user, query, vacancies, argument, limit)
    half = (len(learning) + 1) // 2

    foundation = [
        {
            "title": f"plan.task.study_profession{argument}",
            "description": "plan.desc.study_profession",
            "priority": Priority.HIGH,
            "estimated_minutes": 60,
        },
        *learning[:half],
    ]
    profile = getattr(user, "student_profile", None)
    if profile is not None and profile.profile_completion < 80:
        foundation.insert(
            0,
            {
                "title": "plan.task.complete_profile",
                "type": TaskType.PROFILE,
                "priority": Priority.HIGH,
                "estimated_minutes": 20,
            },
        )
    build = [
        *learning[half:],
        {
            "title": "plan.task.talk_to_specialist",
            "description": "plan.desc.talk_to_specialist",
            "estimated_minutes": 60,
        },
    ]
    prove = [
        {
            "title": f"plan.task.try_profession{argument}",
            "description": "plan.desc.try_profession",
            "type": TaskType.PROJECT,
            "priority": Priority.HIGH,
            "estimated_minutes": 600,
        },
        {
            "title": "plan.task.find_place",
            "description": "plan.desc.find_place",
            "type": TaskType.APPLICATION,
            "estimated_minutes": 60,
            # Applying to it closes the task.
            **(
                {"ref_type": "Vacancy", "ref_id": vacancies[0].id} if vacancies else {}
            ),
        },
    ]

    tasks: list[Task] = []
    begins = plan.start_date
    for milestone, steps in zip(milestones, (foundation, build, prove), strict=True):
        days = (milestone.due_date - begins).days
        for position, step in enumerate(steps, start=1):
            skill_id = step.pop("skill_id", None)
            task = Task.objects.create(
                user=user,
                plan=plan,
                milestone=milestone,
                # Spread over the phase, the last one on its final day.
                due_date=begins + timedelta(days=max(1, days * position // len(steps))),
                order=len(tasks),
                source=plan.source,
                **step,
            )
            if skill_id:
                task.related_skills.add(skill_id)
            tasks.append(task)
        begins = milestone.due_date
    return tasks


def _learning(user, query, vacancies, argument, limit) -> list[dict]:
    """What to learn, most specific to the profession first."""
    from apps.common.enums import ModerationStatus
    from apps.learning.models import Course, Enrollment, EnrollmentStatus
    from apps.profiles.models import UserSkill
    from apps.taxonomy.models import Skill

    finished = Enrollment.objects.filter(
        user=user, status=EnrollmentStatus.COMPLETED
    ).values("course_id")
    courses = (
        Course.objects.filter(status=ModerationStatus.PUBLISHED)
        .exclude(id__in=finished)
        .order_by("-rating_avg", "-enrollment_count")
    )
    levels = dict(
        UserSkill.objects.filter(user=user).values_list("skill_id", "proficiency")
    )

    steps: list[dict] = []
    used: set = set()

    def add_course(course, description, priority, skill_id=None):
        used.add(course.id)
        steps.append(
            {
                "title": course.title,
                "description": description,
                "type": TaskType.COURSE,
                "ref_type": "Course",
                "ref_id": course.id,
                "priority": priority,
                "estimated_minutes": course.duration_minutes or 120,
                "skill_id": skill_id,
            }
        )

    if query is not None:
        for course in courses.filter(query)[:limit]:
            add_course(course, f"plan.desc.about_profession{argument}", Priority.HIGH)

    asked: Counter = Counter()
    needed: dict = {}
    for vacancy in vacancies:
        for link in vacancy.skill_links.all():
            asked[link.skill] += 1
            needed[link.skill] = max(needed.get(link.skill, 0), link.min_knowledge_score)
    wanted = [
        (skill, needed[skill], "plan.desc.asked_in_vacancies", Priority.HIGH)
        for skill, _count in asked.most_common()
    ]
    common = {s.slug: s for s in Skill.objects.filter(slug__in=COMMON_SKILLS)}
    wanted += [
        (common[slug], COMMON_LEVEL, "plan.desc.any_profession", Priority.MEDIUM)
        for slug in COMMON_SKILLS
        if slug in common and common[slug] not in asked
    ]

    for skill, level, description, priority in wanted:
        if len(steps) >= limit:
            break
        if levels.get(skill.id, 0) >= max(level, 1):
            continue
        covering = courses.filter(skill_links__skill=skill)
        if skill not in asked:
            # About the skill, not merely touching it: a Python course tagged
            # "problem solving" is no use to a future doctor.
            covering = covering.filter(category_id=skill.category_id)
        if covering.filter(id__in=used).exists():
            continue
        course = covering.first()
        if course is not None:
            add_course(course, description, priority, skill.id)
        else:
            steps.append(
                {
                    "title": f"plan.task.learn_skill::{skill.name}",
                    "description": description,
                    "priority": priority,
                    "estimated_minutes": 180,
                    "skill_id": skill.id,
                }
            )
    return steps
