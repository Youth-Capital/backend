from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    CustomCareerPathView,
    MatchScoresView,
    MyEducationViewSet,
    MyProfileView,
    MySkillsViewSet,
    OnboardingView,
    OrientationCompleteView,
    OrientationView,
    PublicProfileView,
    StudentDashboardView,
)

app_name = "profiles"

router = DefaultRouter()
router.register("skills", MySkillsViewSet, basename="my-skill")
router.register("education", MyEducationViewSet, basename="my-education")

urlpatterns = [
    path("profile/", MyProfileView.as_view(), name="my-profile"),
    path("onboarding/", OnboardingView.as_view(), name="onboarding"),
    path("orientation/", OrientationView.as_view(), name="orientation"),
    path(
        "orientation/complete/",
        OrientationCompleteView.as_view(),
        name="orientation-complete",
    ),
    path("career-path/", CustomCareerPathView.as_view(), name="custom-career-path"),
    path("match-scores/", MatchScoresView.as_view(), name="match-scores"),
    path("dashboard/", StudentDashboardView.as_view(), name="student-dashboard"),
    path("users/<uuid:user_id>/", PublicProfileView.as_view(), name="public-profile"),
    path("", include(router.urls)),
]
