from django.urls import path

from auxo.chat import views

_action = views.ConversationActionView.as_view

urlpatterns = [
    path("chat/sidebar", views.SidebarView.as_view()),
    path("chat/summary", views.SummaryView.as_view()),
    path("chat/people", views.PeopleView.as_view()),
    path("chat/changes", views.ChangesView.as_view()),
    path("chat/search", views.SearchView.as_view()),
    path("chat/channels", views.ChannelsView.as_view()),
    path("chat/directs", views.DirectsView.as_view()),
    path("chat/projects/<uuid:project_id>", views.ProjectConversationView.as_view()),
    path("chat/conversations/<uuid:conversation_id>", views.ConversationView.as_view()),
    path("chat/conversations/<uuid:conversation_id>/messages", views.MessagesView.as_view()),
    path("chat/conversations/<uuid:conversation_id>/pins", views.PinsView.as_view()),
    path("chat/conversations/<uuid:conversation_id>/join", _action(action="join")),
    path("chat/conversations/<uuid:conversation_id>/leave", _action(action="leave")),
    path("chat/conversations/<uuid:conversation_id>/archive", _action(action="archive")),
    path("chat/conversations/<uuid:conversation_id>/read", _action(action="read")),
    path("chat/conversations/<uuid:conversation_id>/members", _action(action="members")),
    path("chat/messages/<uuid:message_id>", views.MessageDetailView.as_view()),
    path("chat/messages/<uuid:message_id>/thread", views.ThreadView.as_view()),
    path("chat/messages/<uuid:message_id>/pin", views.PinView.as_view()),
    path("chat/messages/<uuid:message_id>/reactions", views.ReactionView.as_view()),
    path("chat/attachments/<uuid:attachment_id>", views.AttachmentView.as_view()),
]
