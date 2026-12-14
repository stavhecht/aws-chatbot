// Frontend configuration.
// scripts/deploy.sh overwrites this file automatically with the real values.
//
// apiUrl : API Gateway invoke URL (stage URL, no trailing slash)
// auth   : null  -> guest mode (Tasks 8-12): a random user id is kept in localStorage
//          {...}  -> Cognito login (Tasks 13-15)
window.CHAT_CONFIG = {
  apiUrl: "https://REPLACE_ME.execute-api.us-east-1.amazonaws.com/prod",
  auth: null,
  // auth: {
  //   domain: "https://academic-chat-123456789012.auth.us-east-1.amazoncognito.com",
  //   clientId: "REPLACE_WITH_APP_CLIENT_ID"
  // }
};
