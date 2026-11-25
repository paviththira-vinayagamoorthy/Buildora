
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";

const API = (
  import.meta.env.VITE_API_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

function getToken() {
  return (
    localStorage.getItem("buildora_access_token") ||
    sessionStorage.getItem("buildora_access_token")
  );
}

async function apiRequest(path, options = {}) {
  const token = getToken();

  if (!token) {
    throw new Error("Please sign in again.");
  }

  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      ...options.headers,
    },
  });

  const data = await response.json().catch(() => null);

  if (!response.ok) {
    throw new Error(data?.detail || "Request failed.");
  }

  return data;
}

export default function CompanyMembers() {
  const { organizationId } = useParams();

  const [members, setMembers] = useState([]);
  const [myMembership, setMyMembership] = useState(null);
  const [promotionRequests, setPromotionRequests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [requestBusy, setRequestBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(null);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  async function loadMembers() {
    try {
      setLoading(true);
      setError("");

      const [data, me] = await Promise.all([
        apiRequest(`/organizations/${organizationId}/members`),
        apiRequest(`/organizations/${organizationId}/my-membership`),
      ]);

      setMembers(Array.isArray(data) ? data : []);
      setMyMembership(me);

      if (me.member_role === "organization_admin") {
        const requests = await apiRequest(
          `/organizations/${organizationId}/promotion-requests`
        );

        setPromotionRequests(
          Array.isArray(requests) ? requests : []
        );
      } else {
        setPromotionRequests([]);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (organizationId) {
      loadMembers();
    }
  }, [organizationId]);

  async function requestPromotion() {
    if (!window.confirm("Request promotion to Company Admin?")) {
      return;
    }

    try {
      setRequestBusy(true);
      setError("");
      setSuccess("");

      await apiRequest(
        `/organizations/${organizationId}/promotion-requests`,
        { method: "POST" }
      );

      setSuccess(
        "Promotion request sent successfully. Waiting for Company Admin approval."
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setRequestBusy(false);
    }
  }

  async function reviewPromotion(requestId, action) {
    if (
      !window.confirm(
        `Do you want to ${action} this promotion request?`
      )
    ) {
      return;
    }

    try {
      setReviewBusy(requestId);
      setError("");
      setSuccess("");

      await apiRequest(
        `/organizations/${organizationId}/promotion-requests/${requestId}/${action}`,
        { method: "PATCH" }
      );

      await loadMembers();

      setSuccess(
        `Promotion request ${
          action === "approve" ? "approved" : "rejected"
        } successfully.`
      );
    } catch (err) {
      setError(err.message);
    } finally {
      setReviewBusy(null);
    }
  }


async function demoteAdmin(member) {
  if (
    myMembership?.member_role !== "organization_admin" ||
    String(myMembership.user_id) === String(member.user_id) ||
    member.member_role !== "organization_admin"
  ) {
    return;
  }

  if (
    !window.confirm(
      `Are you sure you want to demote ${
        member.full_name || member.email
      } to Quantity Surveyor?`
    )
  ) {
    return;
  }

  try {
    setReviewBusy(`demote-${member.user_id}`);
    setError("");
    setSuccess("");

    await apiRequest(
      `/organizations/${organizationId}/members/${member.user_id}/role`,
      {
        method: "PATCH",
        body: JSON.stringify({ member_role: "qs" }),
      }
    );

    await loadMembers();
    setSuccess("Company Admin demoted to QS successfully.");
  } catch (err) {
    setError(err.message);
  } finally {
    setReviewBusy(null);
  }
}

  return (
    <main className="mx-auto max-w-5xl p-6">
      <h1 className="text-2xl font-bold text-[#352A3D]">
        Company Members
      </h1>

      <p className="mt-2 text-sm text-[#6D646C]">
        Company members and promotion requests.
      </p>

      {["qs", "staff"].includes(myMembership?.member_role) && (
        <button
          type="button"
          onClick={requestPromotion}
          disabled={requestBusy}
          className="mt-5 rounded-lg bg-[#352A3D] px-5 py-3 font-semibold text-white disabled:opacity-50"
        >
          {requestBusy
            ? "Sending Request..."
            : "Request Promotion"}
        </button>
      )}

      {error && (
        <p role="alert" className="mt-4 text-red-700">
          {error}
        </p>
      )}

      {success && (
        <p role="status" className="mt-4 text-green-700">
          {success}
        </p>
      )}

      {loading ? (
        <p className="mt-6">Loading members...</p>
      ) : (
        <>
          {myMembership?.member_role ===
            "organization_admin" && (
            <section className="mt-6 rounded-xl border border-[#E3D6CA] bg-white p-5">
              <h2 className="text-xl font-bold text-[#352A3D]">
                Promotion Requests
              </h2>

              {promotionRequests.length === 0 ? (
                <p className="mt-3 text-sm text-gray-500">
                  No pending promotion requests.
                </p>
              ) : (
                <div className="mt-4 space-y-3">
                  {promotionRequests.map((request) => {
                    const member = members.find(
                      (item) =>
                        String(item.user_id) ===
                        String(request.user_id)
                    );

                    return (
                      <div
                        key={request.id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4"
                      >
                        <div>
                          <p className="font-semibold text-[#352A3D]">
                            {member?.full_name ||
                              member?.email ||
                              `User #${request.user_id}`}
                          </p>

                          <p className="text-sm text-gray-500">
                            Requested Company Admin promotion
                          </p>
                        </div>

                        <div className="flex gap-2">
                          <button
                            type="button"
                            disabled={reviewBusy !== null}
                            onClick={() =>
                              reviewPromotion(
                                request.id,
                                "approve"
                              )
                            }
                            className="rounded-lg bg-green-700 px-4 py-2 text-white disabled:opacity-50"
                          >
                            {reviewBusy === request.id
                              ? "Processing..."
                              : "Approve"}
                          </button>

                          <button
                            type="button"
                            disabled={reviewBusy !== null}
                            onClick={() =>
                              reviewPromotion(
                                request.id,
                                "reject"
                              )
                            }
                            className="rounded-lg bg-red-700 px-4 py-2 text-white disabled:opacity-50"
                          >
                            Reject
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}

          <div className="mt-6 space-y-3">
            {members.map((member) => (
              <div
                key={member.user_id}
                className="flex items-center justify-between gap-4 rounded-xl border border-[#E3D6CA] bg-white p-4"
              >

{myMembership?.member_role === "organization_admin" &&
  member.member_role === "organization_admin" &&
  String(myMembership.user_id) !== String(member.user_id) && (
    <button
      type="button"
      disabled={reviewBusy !== null}
      onClick={() => demoteAdmin(member)}
      className="rounded-lg bg-[#352A3D] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
    >
      {reviewBusy === `demote-${member.user_id}`
        ? "Demoting..."
        : "Demote to QS"}
    </button>
  )}

                <div>
                  <p className="font-semibold text-[#352A3D]">
                    {member.full_name ||
                      member.email ||
                      `User #${member.user_id}`}
                  </p>

                  <p className="text-sm text-[#6D646C]">
                    {member.member_role ===
                    "organization_admin"
                      ? "Company Admin"
                      : member.member_role === "qs"
                        ? "Quantity Surveyor"
                        : member.member_role}
                  </p>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </main>
  );
}
