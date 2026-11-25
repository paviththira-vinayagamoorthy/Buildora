export async function updateMemberRole(
  organizationId,
  userId,
  newRole,
  token
) {
  const response = await fetch(
    `${import.meta.env.VITE_API_URL}/organizations/${organizationId}/members/${userId}/role`,
    {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        member_role: newRole,
      }),
    }
  );

  const data = await response.json();

  if (!response.ok) {
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : "Role update failed"
    );
  }

  return data;
}